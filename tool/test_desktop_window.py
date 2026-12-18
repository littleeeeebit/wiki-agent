"""The desktop window keeps HTML5 drag and drop for the page.

The oneshot feature board's cards move by native HTML drag events. On Windows Tauri's own drop handler replaces
WebView2's drop target, so a drag starts and no dragover or drop ever arrives; measured in the real window, the
page logged `dragstart` alone with the handler on and `dragstart`, `dragenter`, `dragover`, `drop` with
`disable_drag_drop_handler`. Every window is built by `builder()`, so the flag belongs there.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_every_desktop_window_disables_the_shell_drag_drop_handler():
    source = (ROOT / "web" / "src-tauri" / "src" / "main.rs").read_text(encoding="utf-8")
    # `builder()` is the only place a window is made: the main one, another window, settings, updates.
    assert len(re.findall(r"WebviewWindowBuilder::new\(", source)) == 1
    builder = source[source.index("fn builder<"): source.index("fn window(")]
    assert ".disable_drag_drop_handler()" in builder
