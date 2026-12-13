"""Headless contracts for edge-docked and collapsible Sprachball behavior."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import desktop


class DockLogicTests(unittest.TestCase):
    def test_snap_to_nearest_edge_and_clamp_vertical_bounds(self):
        area = (0, 0, 1920, 1040)
        w, h = desktop.dock_size(False)

        # Closer to right edge -> snaps flush to right
        edge, x, y, anchor = desktop.snap_to_edge(1200, 300, w, h, area)
        self.assertEqual(edge, "right")
        self.assertEqual(x, 1920 - w)
        self.assertEqual(y, 300)
        self.assertEqual(anchor, 1916)

        # Closer to left edge -> snaps flush to left
        edge, x, y, anchor = desktop.snap_to_edge(200, 300, w, h, area)
        self.assertEqual(edge, "left")
        self.assertEqual(x, 0)
        self.assertEqual(y, 300)
        self.assertEqual(anchor, 4)

        # Clamps above top and below bottom (respecting taskbar work area)
        _, _, y_top, _ = desktop.snap_to_edge(1800, -50, w, h, area)
        self.assertEqual(y_top, 8)
        _, _, y_bot, _ = desktop.snap_to_edge(1800, 1200, w, h, area)
        self.assertEqual(y_bot, 1040 - h - 8)

    def test_snap_supports_negative_multimonitor_coordinates(self):
        left_monitor = (-1920, 0, 0, 1040)
        w, h = desktop.dock_size(True)
        edge, x, y, anchor = desktop.snap_to_edge(-1800, 220, w, h, left_monitor)
        self.assertEqual(edge, "left")
        self.assertEqual(x, -1920)
        self.assertEqual(y, 220)
        self.assertEqual(anchor, -1916)

        edge, x, y, anchor = desktop.snap_to_edge(-100, 220, w, h, left_monitor)
        self.assertEqual(edge, "right")
        self.assertEqual(x, 0 - w)
        self.assertEqual(anchor, -4)

    def test_place_toast_avoids_overlapping_dock_on_both_edges(self):
        area = (0, 0, 1920, 1040)
        # Right edge -> toast sits to the left of dock
        tx, ty = desktop.place_toast(1862, 200, 58, 96, 300, 60, "right", area)
        self.assertEqual(tx + 300 + 10, 1862)
        self.assertEqual(ty, 200)

        # Left edge -> toast sits to the right of dock
        tx, ty = desktop.place_toast(0, 200, 58, 96, 300, 60, "left", area)
        self.assertEqual(tx, 68)
        self.assertEqual(ty, 200)

        # Bottom clamping
        _, ty = desktop.place_toast(1862, 1020, 14, 58, 300, 80, "right", area)
        self.assertEqual(ty, 1040 - 80 - 8)

    def test_load_dock_persists_and_recovers_from_invalid_values(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(desktop.load_dock(root), desktop.DEFAULT_DOCK)

            # CLI overrides persist
            args = SimpleNamespace(edge="left", collapsed=True)
            chosen = desktop.load_dock(root, args)
            self.assertEqual(chosen["edge"], "left")
            self.assertTrue(chosen["collapsed"])
            self.assertEqual(desktop.load_dock(root), chosen)

            # Corrupt file falls back cleanly
            (root / "dock.json").write_text(
                json.dumps({"edge": "top", "collapsed": "yes", "y": "NaN", "anchor_x": True}),
                encoding="utf-8",
            )
            self.assertEqual(desktop.load_dock(root), desktop.DEFAULT_DOCK)


class DockInteractionTests(unittest.TestCase):
    def make_app(self, collapsed=False, edge="right"):
        app = desktop.App.__new__(desktop.App)
        app.collapsed = collapsed
        app.dock_edge = edge
        app.dock_y = 200
        app.dock_anchor_x = 1916 if edge == "right" else 4
        app.hover_zone = None
        app.capture = None
        app.busy = False
        app.last_external = None
        app.drag = None
        app.root = Mock(
            winfo_x=Mock(return_value=1862 if edge == "right" else 0),
            winfo_y=Mock(return_value=200),
            winfo_screenwidth=Mock(return_value=1920),
            winfo_screenheight=Mock(return_value=1080),
        )
        app.canvas = Mock()
        app.set_collapsed = Mock()
        app.apply_dock = Mock()
        app.toggle = Mock()
        app._work_area = Mock(return_value=(0, 0, 1920, 1040))
        return app

    def test_click_collapse_zone_collapses_without_recording(self):
        app = self.make_app(collapsed=False)
        with patch.object(desktop.win, "capture_target") as cap:
            app.drag_start(SimpleNamespace(x_root=1890, y_root=210, y=10))
            app.drag_end(SimpleNamespace(x_root=1890, y_root=210, y=10))
        cap.assert_not_called()
        app.toggle.assert_not_called()
        app.set_collapsed.assert_called_once_with(True)

    def test_click_collapsed_tab_expands_without_recording(self):
        app = self.make_app(collapsed=True)
        with patch.object(desktop.win, "capture_target") as cap:
            app.drag_start(SimpleNamespace(x_root=1912, y_root=220, y=20))
            app.drag_end(SimpleNamespace(x_root=1912, y_root=220, y=20))
        cap.assert_not_called()
        app.toggle.assert_not_called()
        app.set_collapsed.assert_called_once_with(False)

    def test_click_record_zone_captures_target_and_toggles(self):
        app = self.make_app(collapsed=False)
        fake_target = object()
        with patch.object(desktop.win, "capture_target", return_value=fake_target):
            app.drag_start(SimpleNamespace(x_root=1890, y_root=255, y=55))
            app.drag_end(SimpleNamespace(x_root=1890, y_root=255, y=55))
        app.toggle.assert_called_once_with(fake_target)
        app.set_collapsed.assert_not_called()

    def test_drag_across_screen_snaps_to_opposite_edge_without_triggering_click(self):
        app = self.make_app(collapsed=False, edge="right")
        app.drag_start(SimpleNamespace(x_root=1890, y_root=255, y=55))
        app.drag_move(SimpleNamespace(x_root=100, y_root=420, y=55))
        app.drag_end(SimpleNamespace(x_root=100, y_root=420, y=55))
        app.toggle.assert_not_called()
        app.set_collapsed.assert_not_called()
        self.assertEqual(app.dock_edge, "left")
        self.assertEqual(app.dock_y, 365)
        app.apply_dock.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
