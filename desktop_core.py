"""Local, durable Windows edge-docked voice dictation bar (Sprachball).

No network access on import or startup. Dictations are recorded locally as 16 kHz
mono PCM, recovered safely on crash, and transcribed locally via Whisper or
optionally via the OpenAI transcription API.
"""
from __future__ import annotations

from array import array
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
import uuid
import wave

import desktop_i18n as i18n

RATE = 16000
SAMPLE_BYTES = 2
CHUNK_SECONDS = 600  # 19.2 MB PCM, below 25 MB upload boundary
AUTO_CHUNK_SECONDS = 60
AUTO_THRESHOLD_SECONDS = 60
# Verified against https://developers.openai.com/api/docs/models/gpt-transcribe
# on 2026-11-10. Estimates include uncertain requests, never claim actual billing.
MODELS = {"gpt-transcribe": 0.0045}
DEFAULT_INBOX = Path(os.environ.get("SPRACHBALL_EXPORT_DIR") or (Path.home() / "Documents" / "Sprachball" / "Inbox"))


class SetupError(RuntimeError):
    """Sanitized, user-facing setup error (never contains secrets or SDK bodies)."""

    def __init__(self, message: str, message_key: str | None = None):
        super().__init__(message)
        self.message_key = message_key


def export_dir_configured(env=None) -> bool:
    source = os.environ if env is None else env
    return bool(source.get("SPRACHBALL_EXPORT_DIR", "").strip())


def whisper_model_path(env=None) -> Path:
    source = os.environ if env is None else env
    cache_root = Path(source.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return cache_root / "whisper" / "small.pt"


def resolve_spoken_language(language=None, env=None) -> str | None:
    """Resolve spoken language to an ISO code or None for auto-detect."""
    if language is not None:
        normalized = i18n.normalize_spoken_language(language)
        return None if normalized in (None, "auto") else normalized
    source = os.environ if env is None else env
    if "SPRACHBALL_LANGUAGE" in source:
        normalized = i18n.normalize_spoken_language(source["SPRACHBALL_LANGUAGE"])
        return None if normalized in (None, "auto") else normalized
    return None


def atomic_json(path: Path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(7):
        try:
            os.replace(tmp, path)
            break
        except PermissionError:
            # Windows scanners/readers may briefly deny delete-sharing. Keep
            # the complete fsynced temporary file and retry only the rename.
            if attempt == 6:
                raise
            time.sleep(0.02 * 2 ** attempt)


def inside(path, parent):
    return Path(path).resolve().is_relative_to(Path(parent).resolve())


def watched_dirs():
    cfg_path = os.environ.get("SPRACHBALL_WATCHER_CONFIG", "").strip()
    if cfg_path:
        config = Path(cfg_path)
        if config.exists():
            cfg = json.loads(config.read_text(encoding="utf-8-sig"))
            return [Path(p) for p in (cfg.get("ordner") or [str(DEFAULT_INBOX)])]
    return [DEFAULT_INBOX]


def ffmpeg_path():
    found = shutil.which("ffmpeg")
    if found:
        return found
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        winget_link = Path(local_app) / "Microsoft/WinGet/Links/ffmpeg.exe"
        if winget_link.is_file():
            return str(winget_link)
        root = Path(local_app) / "Microsoft/WinGet/Packages"
        for pattern in ("Gyan.FFmpeg_*/ffmpeg-*/bin/ffmpeg.exe", "*FFmpeg*/*/bin/ffmpeg.exe", "*FFmpeg*/bin/ffmpeg.exe"):
            matches = sorted(root.glob(pattern))
            if matches:
                return str(matches[0])
    raise SetupError(i18n.t("err_ffmpeg_missing"), "err_ffmpeg_missing")


def runtime_status(env=None) -> dict[str, bool]:
    """Fast, secret-free readiness check without importing heavy ML libraries."""
    source = os.environ if env is None else env
    try:
        ffmpeg_path()
        has_ffmpeg = True
    except RuntimeError:
        has_ffmpeg = False
    has_whisper = (importlib.util.find_spec("whisper") is not None
                   and importlib.util.find_spec("torch") is not None)
    has_whisper_model = whisper_model_path(source).is_file()
    has_openai = importlib.util.find_spec("openai") is not None
    has_api_key = bool(source.get("OPENAI_API_KEY", "").strip())
    return {
        "ffmpeg": has_ffmpeg,
        "whisper": has_whisper,
        "whisper_model": has_whisper_model,
        "openai": has_openai,
        "api_key": has_api_key,
    }


def setup_hint_key(mode: str, status: dict[str, bool] | None = None) -> str | None:
    """Return a single actionable i18n hint key for the chosen mode, or None if ready."""
    info = runtime_status() if status is None else status
    if not info.get("ffmpeg", True):
        return "hint_ffmpeg_missing"
    if mode == "gpt-transcribe":
        if not info.get("openai", True):
            return "hint_openai_pkg_missing"
        if not info.get("api_key", False):
            return "hint_api_key_missing"
        return None
    if mode == "local":
        if not info.get("whisper", False):
            return "hint_whisper_missing"
        if not info.get("whisper_model", False):
            return "hint_whisper_model_missing"
        return None
    # mode == "auto"
    if not info.get("whisper", False) and not info.get("api_key", False):
        return "hint_both_missing"
    if not info.get("whisper", False):
        return "hint_auto_whisper_missing"
    if not info.get("api_key", False):
        return "hint_auto_key_missing"
    if not info.get("whisper_model", False):
        return "hint_whisper_model_missing"
    return None


def audio_devices():
    p = subprocess.run([ffmpeg_path(), "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                       capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return re.findall(r'"([^"\r\n]+)" \(audio\)', p.stderr.decode("utf-8", "replace"))


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        # Fail closed if the watcher config cannot be read/parsed.
        if any(inside(self.root, d) or inside(d, self.root) for d in watched_dirs()):
            raise ValueError(i18n.t("err_store_inside_watched"))
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def new(self):
        sid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:12]
        folder = self.root / sid
        folder.mkdir()
        value = {"id": sid, "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
                 "state": "recording", "text": "", "seconds": 0, "transcriptions": {},
                 "agent_export": None, "capture_error": None}
        atomic_json(folder / "session.json", value)
        return value

    def folder(self, session):
        sid = session["id"]
        if not re.fullmatch(r"\d{8}-\d{6}-[a-f0-9]{12}", sid):
            raise ValueError(i18n.t("err_invalid_session_id"))
        return self.root / sid

    def save(self, session):
        with self.lock:
            atomic_json(self.folder(session) / "session.json", session)

    def sessions(self):
        result = []
        for p in sorted(self.root.glob("*/session.json"), reverse=True):
            try:
                v = json.loads(p.read_text(encoding="utf-8"))
                if self.folder(v) == p.parent and v.get("state") != "discarded":
                    result.append(v)
            except (ValueError, KeyError, OSError):
                continue
        return result

    def recover(self):
        recovered = []
        for s in self.sessions():
            if s["state"] == "recording":
                self.finalize(s)
                s["capture_error"] = i18n.t("err_recovered_capture")
                self.save(s)
                recovered.append(s["id"])
        return recovered

    def finalize(self, session):
        folder = self.folder(session)
        raw = folder / "capture.pcm"
        n = raw.stat().st_size // SAMPLE_BYTES * SAMPLE_BYTES if raw.exists() else 0
        if n:
            tmp = folder / "audio.tmp.wav"
            with raw.open("rb") as src, wave.open(str(tmp), "wb") as dst:
                dst.setparams((1, SAMPLE_BYTES, RATE, 0, "NONE", "not compressed"))
                remaining = n
                while remaining:
                    data = src.read(min(1024 * 1024, remaining))
                    if not data:
                        raise OSError(i18n.t("err_changed_during_recovery"))
                    dst.writeframesraw(data)
                    remaining -= len(data)
            os.replace(tmp, folder / "audio.wav")
        session.update(state="ready" if n else "empty", seconds=n / (RATE * SAMPLE_BYTES))
        self.save(session)

    def discard(self, session):
        # Only files produced by this recorder in its validated session folder.
        folder = self.folder(session)
        session.update(state="discarded", text="", transcriptions={})
        self.save(session)
        for name in ("capture.pcm", "audio.wav", "audio.tmp.wav", "chunk.wav", "capture-error.log"):
            (folder / name).unlink(missing_ok=True)

    def export(self, session, destination):
        destination = Path(destination).resolve()
        if any(inside(destination, d) for d in watched_dirs()):
            raise ValueError(i18n.t("err_export_watched"))
        if inside(destination, self.root):
            raise ValueError(i18n.t("err_export_inside_store"))
        # Never silently replace any existing user file.
        with (self.folder(session) / "audio.wav").open("rb") as src, destination.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        if session["text"]:
            text_path = destination.with_suffix(".txt")
            with text_path.open("x", encoding="utf-8") as f:
                f.write(session["text"])
        return destination


class Capture:
    def __init__(self, store, session, device=None, fixture=None):
        self.store, self.session = store, session
        self.is_fixture = fixture is not None
        self.error = None
        self.folder = store.folder(session)
        command = [ffmpeg_path(), "-hide_banner", "-loglevel", "error", "-nostdin"]
        if fixture:
            command += ["-re", "-i", str(Path(fixture).resolve())]
        else:
            if not device:
                raise ValueError(i18n.t("err_select_mic"))
            command += ["-f", "dshow", "-i", "audio=" + device]
        command += ["-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1"]
        self.log = (self.folder / "capture-error.log").open("wb")
        self.process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=self.log,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.thread = threading.Thread(target=self._write, daemon=True)
        self.thread.start()

    def _write(self):
        try:
            with (self.folder / "capture.pcm").open("xb", buffering=0) as dst:
                while True:
                    data = self.process.stdout.read(4096)
                    if not data:
                        break
                    dst.write(data)
                    os.fsync(dst.fileno())
        except Exception as exc:
            self.error = type(exc).__name__
        finally:
            self.process.stdout.close()

    @property
    def seconds(self):
        p = self.folder / "capture.pcm"
        return p.stat().st_size / (RATE * SAMPLE_BYTES) if p.exists() else 0

    def stop(self):
        # Only the child process started by this Capture instance is stopped.
        was_running = self.process.poll() is None
        if was_running:
            self.process.terminate()
        exit_code = self.process.wait(timeout=10)
        self.thread.join(timeout=10)
        self.log.close()
        if self.thread.is_alive():
            raise RuntimeError(i18n.t("err_capture_still_stopping"))
        self.store.finalize(self.session)
        self.session["capture_end"] = ("manual_stop" if was_running else
                                       "fixture_end" if self.is_fixture and exit_code == 0 else
                                       "unexpected_stream_end")
        if self.error or self.session["state"] == "empty":
            self.session["capture_error"] = i18n.t("err_capture_failed")
        elif self.session["capture_end"] == "unexpected_stream_end":
            self.session["capture_error"] = i18n.t("err_capture_aborted")
        self.store.save(self.session)


def chunks(path, chunk_seconds=CHUNK_SECONDS):
    if not isinstance(chunk_seconds, (int, float)) or not math.isfinite(chunk_seconds) or not 0 < chunk_seconds <= CHUNK_SECONDS:
        raise ValueError(i18n.t("err_chunk_length"))
    with wave.open(str(path), "rb") as f:
        if (f.getnchannels(), f.getsampwidth(), f.getframerate()) != (1, SAMPLE_BYTES, RATE):
            raise ValueError(i18n.t("err_wav_format"))
        size, total, start, result = max(1, int(chunk_seconds * RATE)), f.getnframes(), 0, []
        while start < total:
            end = min(start + size, total)
            if end < total:
                # Prefer the quietest 100ms in the last 3s before the hard byte
                # limit. No overlap: every sample is included exactly once.
                lookback = min(3 * RATE, end - start)
                f.setpos(end - lookback)
                samples = array("h", f.readframes(lookback))
                window = RATE // 10
                if len(samples) >= window:
                    offset = min(range(0, len(samples) - window + 1, window),
                                 key=lambda i: sum(x * x for x in samples[i:i + window]))
                    end = end - lookback + offset + window // 2
            result.append((start, end - start))
            start = end
        return result


def write_chunk(source, target, start, frames):
    with wave.open(str(source), "rb") as src, wave.open(str(target), "wb") as dst:
        src.setpos(start)
        dst.setparams((1, SAMPLE_BYTES, RATE, 0, "NONE", "not compressed"))
        dst.writeframes(src.readframes(frames))


_local_model = None


def _load_wav_float32(path):
    """Read 16 kHz mono 16-bit PCM WAV directly so Whisper does not need ffmpeg on PATH."""
    import numpy as np
    with wave.open(str(path), "rb") as wf:
        if (wf.getnchannels(), wf.getsampwidth(), wf.getframerate()) != (1, SAMPLE_BYTES, RATE):
            return str(path)
        pcm = wf.readframes(wf.getnframes())
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def local_text(path, language=None):
    global _local_model
    if _local_model is None:
        try:
            import whisper
            import torch
        except ImportError:
            raise SetupError(i18n.t("err_whisper_missing"), "err_whisper_missing") from None
        torch.set_num_threads(2)  # Leave capacity for other local background apps.
        cached = whisper_model_path()
        if cached.is_file():
            _local_model = whisper.load_model(str(cached), device="cpu")
        else:
            if os.environ.get("SPRACHBALL_NO_MODEL_DOWNLOAD", "").strip() == "1":
                raise SetupError(i18n.t("err_whisper_model_missing"), "err_whisper_model_missing")
            try:
                _local_model = whisper.load_model("small", device="cpu")
            except Exception:
                raise SetupError(i18n.t("err_whisper_model_missing"), "err_whisper_model_missing") from None
    lang = resolve_spoken_language(language)
    prompt = os.environ.get("SPRACHBALL_INITIAL_PROMPT", "").strip()
    kwargs = {"fp16": False}
    if lang:
        kwargs["language"] = lang
    if prompt:
        kwargs["initial_prompt"] = prompt
    try:
        audio_input = _load_wav_float32(path)
    except Exception:
        audio_input = str(path)
    return _local_model.transcribe(audio_input, **kwargs)["text"].strip()


def api_client():
    # Single approved secret route, no secret values in persisted state or logs.
    if not os.environ.get("OPENAI_API_KEY", "").strip():
        raise SetupError(i18n.t("err_api_key_missing"), "err_api_key_missing")
    try:
        from openai import OpenAI
    except ImportError:
        raise SetupError(i18n.t("err_openai_pkg_missing"), "err_openai_pkg_missing") from None
    return OpenAI(max_retries=0, timeout=90)


def _api_transcribe_kwargs(file_obj, model, lang):
    kwargs = {"file": file_obj, "model": model, "response_format": "json"}
    if lang:
        kwargs["languages"] = [lang]
    return kwargs


def transcribe(store, session, model="local", client=None, progress=lambda *_: None, cancel=None, language=None):
    if model != "local" and model not in MODELS:
        raise ValueError(i18n.t("err_unsupported_model"))
    folder = store.folder(session)
    source = folder / "audio.wav"
    with source.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    state = session["transcriptions"].setdefault(model, {"sha256": digest, "parts": {}, "attempts": []})
    if state["sha256"] != digest:
        raise ValueError(i18n.t("err_audio_changed"))
    parts = chunks(source)
    lang = resolve_spoken_language(language)
    if model != "local" and client is None:
        client = api_client()
    try:
        for index, (start, frames) in enumerate(parts):
            if cancel and cancel.is_set():
                break
            key = str(index)
            if key in state["parts"]:
                continue
            chunk = folder / "chunk.wav"
            write_chunk(source, chunk, start, frames)
            attempt = {"part": index, "seconds": frames / RATE, "status": "in_flight"}
            state["attempts"].append(attempt)
            store.save(session)
            progress(index, len(parts))
            try:
                if model == "local":
                    text = local_text(chunk) if language is None else local_text(chunk, language=lang or "auto")
                else:
                    with chunk.open("rb") as f:
                        response = client.audio.transcriptions.create(**_api_transcribe_kwargs(f, model, lang))
                    text = response.text
                state["parts"][key] = text.strip()
                attempt["status"] = "complete"
                session["text"] = "\n\n".join(state["parts"][str(i)] for i in range(len(parts)) if str(i) in state["parts"])
                store.save(session)
            except SetupError:
                attempt["status"] = "failed_or_unknown"
                store.save(session)
                raise
            except Exception:
                # API exception bodies can contain arbitrary server/credential data.
                # Store no exception string; uncertain billing is visible on retry.
                attempt["status"] = "failed_or_unknown"
                store.save(session)
                raise RuntimeError(i18n.t("err_transcribe_interrupted")) from None
            finally:
                chunk.unlink(missing_ok=True)
        return session["text"]
    finally:
        if client is not None and hasattr(client, "close"):
            client.close()


def transcribe_automatic(store, session, mode="auto", threshold_seconds=AUTO_THRESHOLD_SECONDS,
                         chunk_seconds=AUTO_CHUNK_SECONDS, progress=lambda *_: None,
                         cancel=None, client=None, language=None):
    """Transcribe a finalized WAV, resuming durable chunks without automatic API retries.

    Auto uses local Whisper through the inclusive threshold, otherwise GPT.
    Every selected engine has its own resumable result in automatic.runs. A
    saved plan wins over changed chunk settings on resume. API failure (including
    an interrupted/uncertain request from an earlier run) makes that run use local
    transcription for all remaining parts. Sources and successful parts survive.
    progress(index, total) is called before a missing part; cancellation is checked
    again afterwards. Only this worker should mutate a session while it runs.
    """
    if mode not in ("auto", "local", "gpt-transcribe"):
        raise ValueError(i18n.t("err_unsupported_mode"))
    if not isinstance(threshold_seconds, (int, float)) or not math.isfinite(threshold_seconds) or threshold_seconds < 0:
        raise ValueError(i18n.t("err_threshold_nonnegative"))
    folder = store.folder(session)
    source = folder / "audio.wav"
    plan = chunks(source, chunk_seconds)
    if not plan:
        raise ValueError(i18n.t("err_no_ready_audio"))
    duration = sum(frames for _, frames in plan) / RATE
    with source.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    selected = "local" if mode == "auto" and duration <= threshold_seconds else "gpt-transcribe" if mode == "auto" else mode
    lang = resolve_spoken_language(language)
    lang_tag = lang or "auto"
    automatic = session.setdefault("transcriptions", {}).setdefault("automatic", {"sha256": digest, "runs": {}})
    if automatic["sha256"] != digest:
        raise ValueError(i18n.t("err_audio_changed"))
    state = automatic["runs"].setdefault(selected, {
        "plan": plan, "chunk_seconds": chunk_seconds, "parts": {}, "part_models": {},
        "attempts": [], "fallback_used": False, "language": lang_tag,
    })
    plan = state["plan"]
    # If a completed run is explicitly re-transcribed with a different spoken language,
    # re-run with the new language while never discarding incomplete/uncertain API runs.
    has_incomplete_api = any(a["model"] != "local" and a["status"] != "complete" for a in state["attempts"])
    if state.get("language", lang_tag) != lang_tag and len(state["parts"]) == len(plan) and not has_incomplete_api:
        state["parts"] = {}
        state["part_models"] = {}
        state["language"] = lang_tag
    # A crash after persisting in_flight may already have incurred a charge.
    # Resume locally instead of silently submitting the same API chunk again.
    if selected != "local" and any(a["model"] == selected and a["status"] != "complete"
                                   for a in state["attempts"]):
        state["fallback_used"] = True
    strategy = {"mode": mode, "selected_model": selected, "threshold_seconds": threshold_seconds,
                "chunk_seconds": state["chunk_seconds"], "duration_seconds": duration,
                "language": lang_tag, "status": "running", "fallback_used": state["fallback_used"],
                "total_parts": len(plan)}
    session["automatic_strategy"] = strategy
    last_setup_error: SetupError | None = None

    def persist():
        # Missing chunks remain missing; concatenation never invents text.
        session["text"] = "\n\n".join(state["parts"][str(i)] for i in range(len(plan)) if str(i) in state["parts"])
        strategy["completed_parts"] = len(state["parts"])
        strategy["fallback_used"] = state["fallback_used"]
        strategy["estimated_usd"] = duration / 60 * MODELS.get(selected, 0)
        strategy["attempt_estimate_usd"] = sum(a["estimated_usd"] for a in state["attempts"])
        store.save(session)

    def attempt(index, frames, engine, chunk):
        nonlocal last_setup_error
        record = {"part": index, "model": engine, "seconds": frames / RATE,
                  "status": "in_flight", "estimated_usd": frames / RATE / 60 * MODELS.get(engine, 0),
                  "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
        state["attempts"].append(record)
        persist()
        try:
            if engine == "local":
                result = local_text(chunk) if language is None else local_text(chunk, language=lang_tag)
            else:
                with chunk.open("rb") as f:
                    result = client.audio.transcriptions.create(**_api_transcribe_kwargs(f, engine, lang)).text
            if not isinstance(result, str):
                raise TypeError(i18n.t("err_invalid_response"))
        except SetupError as exc:
            last_setup_error = exc
            record["status"] = "failed_or_unknown"
            persist()
            return False
        except Exception:
            # Never persist or expose SDK error bodies, URLs, keys or headers.
            record["status"] = "failed_or_unknown"
            persist()
            return False
        state["parts"][str(index)] = result.strip()
        state["part_models"][str(index)] = engine
        record["status"] = "complete"
        persist()
        return True

    persist()
    try:
        for index, (start, frames) in enumerate(plan):
            if cancel and cancel.is_set():
                strategy["status"] = "cancelled"
                break
            if str(index) in state["parts"]:
                continue
            progress(index, len(plan))
            if cancel and cancel.is_set():
                strategy["status"] = "cancelled"
                break
            engine = "local" if state["fallback_used"] else selected
            if engine != "local" and client is None:
                try:
                    client = api_client()
                except Exception as exc:
                    if isinstance(exc, SetupError):
                        last_setup_error = exc
                    # Initialization sends no request and has no estimated charge.
                    state["attempts"].append({"part": index, "model": engine, "seconds": frames / RATE,
                                              "status": "failed_before_request", "estimated_usd": 0,
                                              "started": time.strftime("%Y-%m-%dT%H:%M:%S")})
                    state["fallback_used"] = True
                    engine = "local"
                    persist()
            chunk = folder / "chunk.wav"
            try:
                write_chunk(source, chunk, start, frames)
                okay = attempt(index, frames, engine, chunk)
                if not okay and engine != "local":
                    state["fallback_used"] = True
                    persist()
                    if cancel and cancel.is_set():
                        strategy["status"] = "cancelled"
                        break
                    okay = attempt(index, frames, "local", chunk)
                if not okay:
                    strategy["status"] = "failed"
                    persist()
                    if last_setup_error is not None:
                        raise last_setup_error
                    raise RuntimeError(i18n.t("err_local_interrupted")) from None
            finally:
                chunk.unlink(missing_ok=True)
        else:
            strategy["status"] = "complete"
        persist()
        return session["text"]
    finally:
        if client is not None and hasattr(client, "close"):
            try:
                client.close()
            except Exception:
                pass  # Resource-close errors must not disclose arbitrary SDK data.


def cost_info(session, model):
    state = session.get("transcriptions", {}).get(model, {})
    attempts = list(state.get("attempts", []))
    runs = session.get("transcriptions", {}).get("automatic", {}).get("runs", {})
    attempts += [a for run in runs.values() for a in run["attempts"]
                 if model == "automatic" or a["model"] == model]
    completed = sum(a["seconds"] for a in attempts if a["status"] == "complete")
    uncertain = sum(a["seconds"] for a in attempts if a["status"] not in ("complete", "failed_before_request"))
    rate = MODELS.get(model, 0)
    return {"estimate_usd": session["seconds"] / 60 * rate,
            "completed_seconds": completed, "uncertain_seconds": uncertain,
            "attempt_estimate_usd": sum(a.get("estimated_usd", a["seconds"] / 60 * rate) for a in attempts)}


def handoff(store, session, inbox, *, confirmed=False, test_mode=False):
    if confirmed is not True:
        raise PermissionError(i18n.t("err_export_confirm"))
    inbox = Path(inbox).resolve()
    if test_mode and any(inside(inbox, d) or inside(d, inbox) for d in watched_dirs()):
        raise ValueError(i18n.t("err_export_test_watched"))
    if not test_mode and inbox != DEFAULT_INBOX.resolve():
        raise ValueError(i18n.t("err_export_default_only"))
    if not test_mode and inbox not in [d.resolve() for d in watched_dirs()]:
        raise ValueError(i18n.t("err_export_inactive"))
    if inside(inbox, store.root) or inside(store.root, inbox):
        raise ValueError(i18n.t("err_export_same_store"))
    if session.get("agent_export"):
        return Path(session["agent_export"])  # Idempotent, including after watcher move.
    source = store.folder(session) / "audio.wav"
    if not source.is_file() or session["seconds"] <= 0:
        raise ValueError(i18n.t("err_export_no_audio"))
    inbox.mkdir(parents=True, exist_ok=True)
    name = "notiz-desktop-" + session["id"] + ".wav"
    target = inbox / name
    # Reserve the stable export name in the durable manifest before publishing.
    # On interruption, retry can find the same target in inbox or erledigt.
    for existing in (target, inbox / "erledigt" / name):
        if existing.exists():
            with source.open("rb") as a, existing.open("rb") as b:
                if hashlib.file_digest(a, "sha256").digest() != hashlib.file_digest(b, "sha256").digest():
                    raise FileExistsError(i18n.t("err_export_conflict"))
            session["agent_export"] = str(target)
            store.save(session)
            return target
    tmp = inbox / ("." + name + ".part")
    with source.open("rb") as src, tmp.open("wb") as dst:
        shutil.copyfileobj(src, dst)
        dst.flush()
        os.fsync(dst.fileno())
    os.replace(tmp, target)
    session["agent_export"] = str(target)
    store.save(session)
    return target
