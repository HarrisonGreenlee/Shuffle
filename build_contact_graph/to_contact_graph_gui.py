#!/usr/bin/env python3

"""GUI and CLI for converting patient sequences to contact-graph format.

Input format is detected automatically:

- metadata-aware JSONL is converted to raw format in a temporary file;

- legacy raw sequence input is passed directly to build_contact_graph.exe.

The Convert Clipboard button accepts one file copied directly in Windows

Explorer and places the converted .txt file back on the Windows file clipboard.

Run without arguments for the GUI, or supply input/output paths for the CLI.

"""

from __future__ import annotations

import argparse
import ctypes

import os

import shutil

import subprocess

import sys

import tempfile

import time

import uuid

from ctypes import wintypes

from pathlib import Path

from typing import Iterable

def _enable_windows_high_dpi_awareness() -> None:

    """Enable per-monitor DPI scaling before wxPython creates any windows."""

    if os.name != "nt":

        return

    try:

        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

        return

    except (AttributeError, OSError):

        pass

    try:

        ctypes.windll.shcore.SetProcessDpiAwareness(2)

        return

    except (AttributeError, OSError):

        pass

    try:

        ctypes.windll.user32.SetProcessDPIAware()

    except (AttributeError, OSError):

        pass

_enable_windows_high_dpi_awareness()

try:
    import wx
except ImportError:
    wx = None

try:

    from jsonl_to_raw_sequences import (

        FORMAT_JSONL,

        FORMAT_RAW,

        SequenceFormatError,

        convert_jsonl_to_raw,

        detect_sequence_format,

    )

except ImportError as exc:

    raise SystemExit(

        "Could not import jsonl_to_raw_sequences.py. Keep both Python files "

        "in the same folder."

    ) from exc

EXECUTABLE_NAME = "build_contact_graph.exe"

CF_HDROP = 15

GMEM_MOVEABLE = 0x0002

def find_build_contact_graph_executable() -> Path:

    candidates: list[Path] = []

    if getattr(sys, "frozen", False):

        candidates.append(Path(sys.executable).resolve().parent / EXECUTABLE_NAME)

    candidates.append(Path(__file__).resolve().parent / EXECUTABLE_NAME)

    candidates.append(Path.cwd() / EXECUTABLE_NAME)

    for candidate in candidates:

        if candidate.is_file():

            return candidate.resolve()

    on_path = shutil.which(EXECUTABLE_NAME)

    if on_path:

        return Path(on_path).resolve()

    searched = "\n".join(f"  - {path}" for path in candidates)

    raise FileNotFoundError(

        f"Could not find {EXECUTABLE_NAME}.\n\n"

        "Place it in the same folder as this GUI, run the GUI from its folder, "

        "or add it to PATH.\n\n"

        f"Locations checked:\n{searched}"

    )

def run_contact_graph_builder(

    executable: Path,

    raw_input_path: Path,

    output_path: Path,

    *,

    exit_token: str = "EXIT",

    exit_gap_seconds: float | None = None,

) -> subprocess.CompletedProcess[str]:

    if not exit_token:

        raise ValueError("EXIT token cannot be empty")

    if exit_gap_seconds is not None and exit_gap_seconds < 0:

        raise ValueError("EXIT gap seconds cannot be negative")

    command = [str(executable), str(raw_input_path), str(output_path)]

    if exit_token != "EXIT":

        command.extend(["--exit-token", exit_token])

    if exit_gap_seconds is not None:

        command.extend(["--exit-gap-seconds", str(exit_gap_seconds)])

    result = subprocess.run(

        command,

        text=True,

        capture_output=True,

        check=False,

    )

    if result.returncode != 0:

        details = result.stderr.strip() or result.stdout.strip() or "(no output)"

        raise RuntimeError(

            f"{EXECUTABLE_NAME} failed with exit code {result.returncode}.\n\n"

            f"{details}"

        )

    return result

def convert_to_contact_graph(

    input_path: Path,

    output_path: Path,

    *,

    exit_token: str = "EXIT",

    exit_gap_seconds: float | None = None,

) -> tuple[str, int | None]:

    """Convert JSONL or raw sequence input into contact-graph output."""

    input_path = input_path.resolve()

    output_path = output_path.resolve()

    detected_format = detect_sequence_format(input_path)

    executable = find_build_contact_graph_executable()

    output_path.parent.mkdir(parents=True, exist_ok=True)

    rows_converted: int | None = None

    if detected_format == FORMAT_RAW:

        result = run_contact_graph_builder(

            executable,

            input_path,

            output_path,

            exit_token=exit_token,

            exit_gap_seconds=exit_gap_seconds,

        )

    elif detected_format == FORMAT_JSONL:

        with tempfile.TemporaryDirectory(prefix="contact_graph_") as temp_dir:

            raw_input_path = Path(temp_dir) / "raw_sequences.txt"

            rows_converted = convert_jsonl_to_raw(input_path, raw_input_path)

            result = run_contact_graph_builder(

                executable,

                raw_input_path,

                output_path,

                exit_token=exit_token,

                exit_gap_seconds=exit_gap_seconds,

            )

    else:

        raise SequenceFormatError(

            f"Unsupported detected sequence format: {detected_format!r}"

        )

    if not output_path.is_file():

        raise RuntimeError(

            f"{EXECUTABLE_NAME} reported success, but the expected output file "

            f"was not created: {output_path}"

        )

    if result.stdout.strip():

        print(result.stdout.strip())

    return detected_format, rows_converted

class _POINT(ctypes.Structure):

    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

class _DROPFILES(ctypes.Structure):

    _fields_ = [

        ("pFiles", wintypes.DWORD),

        ("pt", _POINT),

        ("fNC", wintypes.BOOL),

        ("fWide", wintypes.BOOL),

    ]

def _require_windows_clipboard() -> None:

    if os.name != "nt":

        raise RuntimeError(

            "Clipboard file conversion requires Windows Explorer's file clipboard."

        )

def _configure_windows_clipboard_api():

    _require_windows_clipboard()

    user32 = ctypes.windll.user32

    kernel32 = ctypes.windll.kernel32

    shell32 = ctypes.windll.shell32

    user32.OpenClipboard.argtypes = [wintypes.HWND]

    user32.OpenClipboard.restype = wintypes.BOOL

    user32.CloseClipboard.argtypes = []

    user32.CloseClipboard.restype = wintypes.BOOL

    user32.EmptyClipboard.argtypes = []

    user32.EmptyClipboard.restype = wintypes.BOOL

    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]

    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL

    user32.GetClipboardData.argtypes = [wintypes.UINT]

    user32.GetClipboardData.restype = ctypes.c_void_p

    user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]

    user32.SetClipboardData.restype = ctypes.c_void_p

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]

    kernel32.GlobalAlloc.restype = ctypes.c_void_p

    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]

    kernel32.GlobalLock.restype = ctypes.c_void_p

    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

    kernel32.GlobalUnlock.restype = wintypes.BOOL

    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]

    kernel32.GlobalFree.restype = ctypes.c_void_p

    shell32.DragQueryFileW.argtypes = [

        ctypes.c_void_p,

        wintypes.UINT,

        wintypes.LPWSTR,

        wintypes.UINT,

    ]

    shell32.DragQueryFileW.restype = wintypes.UINT

    return user32, kernel32, shell32

def _open_clipboard_with_retry(

    user32,

    *,

    max_attempts: int = 20,

    delay_seconds: float = 0.05,

) -> None:

    for _ in range(max_attempts):

        if user32.OpenClipboard(None):

            return

        time.sleep(delay_seconds)

    raise OSError(

        "Could not open the Windows clipboard; another application may be using it"

    )

def get_file_paths_from_clipboard() -> list[Path]:

    _require_windows_clipboard()

    user32, _kernel32, shell32 = _configure_windows_clipboard_api()

    if not user32.IsClipboardFormatAvailable(CF_HDROP):

        raise ValueError(

            "The clipboard does not contain a copied file. Copy one sequence file "

            "in Windows Explorer, then try again."

        )

    _open_clipboard_with_retry(user32)

    try:

        hdrop = user32.GetClipboardData(CF_HDROP)

        if not hdrop:

            raise OSError(

                "Windows reported file data on the clipboard but it could not be read"

            )

        count = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)

        paths: list[Path] = []

        for index in range(count):

            length = shell32.DragQueryFileW(hdrop, index, None, 0)

            buffer = ctypes.create_unicode_buffer(length + 1)

            shell32.DragQueryFileW(hdrop, index, buffer, length + 1)

            paths.append(Path(buffer.value))

        return paths

    finally:

        user32.CloseClipboard()

def put_file_on_clipboard(file_path: Path) -> None:

    _require_windows_clipboard()

    file_path = file_path.resolve()

    if not file_path.is_file():

        raise FileNotFoundError(f"Cannot copy missing file to clipboard: {file_path}")

    user32, kernel32, _shell32 = _configure_windows_clipboard_api()

    paths_blob = (str(file_path) + "\0\0").encode("utf-16le")

    header = _DROPFILES()

    header.pFiles = ctypes.sizeof(_DROPFILES)

    header.pt = _POINT(0, 0)

    header.fNC = False

    header.fWide = True

    total_size = ctypes.sizeof(_DROPFILES) + len(paths_blob)

    global_handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, total_size)

    if not global_handle:

        raise MemoryError("Windows could not allocate clipboard memory")

    ownership_transferred = False

    try:

        memory = kernel32.GlobalLock(global_handle)

        if not memory:

            raise OSError("Windows could not lock clipboard memory")

        try:

            ctypes.memmove(memory, ctypes.byref(header), ctypes.sizeof(_DROPFILES))

            ctypes.memmove(

                memory + ctypes.sizeof(_DROPFILES),

                paths_blob,

                len(paths_blob),

            )

        finally:

            kernel32.GlobalUnlock(global_handle)

        _open_clipboard_with_retry(user32)

        try:

            if not user32.EmptyClipboard():

                raise OSError("Windows could not clear the clipboard")

            if not user32.SetClipboardData(CF_HDROP, global_handle):

                raise OSError(

                    "Windows could not place the converted file on the clipboard"

                )

            ownership_transferred = True

        finally:

            user32.CloseClipboard()

    finally:

        if not ownership_transferred:

            kernel32.GlobalFree(global_handle)

def _clipboard_cache_root() -> Path:

    local_app_data = os.environ.get("LOCALAPPDATA")

    if local_app_data:

        root = Path(local_app_data) / "PatientSequenceContactGraph" / "clipboard_cache"

    else:

        root = (

            Path(tempfile.gettempdir())

            / "PatientSequenceContactGraph"

            / "clipboard_cache"

        )

    root.mkdir(parents=True, exist_ok=True)

    return root

def _is_within(path: Path, parent: Path) -> bool:

    try:

        path.resolve().relative_to(parent.resolve())

        return True

    except ValueError:

        return False

def cleanup_clipboard_cache(*, preserve: Iterable[Path] = ()) -> None:

    root = _clipboard_cache_root()

    preserved = {path.resolve() for path in preserve}

    for child in root.iterdir():

        try:

            if child.is_dir():

                contained_files = [

                    path.resolve()

                    for path in child.rglob("*")

                    if path.is_file()

                ]

                if any(path in preserved for path in contained_files):

                    continue

                shutil.rmtree(child)

            elif child.resolve() not in preserved:

                child.unlink()

        except OSError:

            continue

def cleanup_stale_clipboard_cache_on_startup() -> None:

    if os.name != "nt":

        return

    preserve: list[Path] = []

    try:

        cache_root = _clipboard_cache_root()

        for path in get_file_paths_from_clipboard():

            if path.is_file() and _is_within(path, cache_root):

                preserve.append(path)

    except Exception:

        pass

    cleanup_clipboard_cache(preserve=preserve)

def convert_file_from_clipboard(

    *,

    exit_token: str = "EXIT",

    exit_gap_seconds: float | None = None,

) -> tuple[Path, str]:

    copied_paths = get_file_paths_from_clipboard()

    files = [path.resolve() for path in copied_paths if path.is_file()]

    if not files:

        raise ValueError(

            "The clipboard does not contain a file. Copy one sequence file in "

            "Windows Explorer and try again."

        )

    if len(files) != 1:

        raise ValueError(

            f"The clipboard contains {len(files)} files. Copy exactly one file."

        )

    input_path = files[0]

    cache_root = _clipboard_cache_root()

    output_dir = cache_root / f"conversion_{uuid.uuid4().hex}"

    output_dir.mkdir(parents=True, exist_ok=False)

    output_path = output_dir / f"{input_path.stem}.txt"

    try:

        detected_format, _ = convert_to_contact_graph(

            input_path,

            output_path,

            exit_token=exit_token,

            exit_gap_seconds=exit_gap_seconds,

        )

        put_file_on_clipboard(output_path)

    except Exception:

        shutil.rmtree(output_dir, ignore_errors=True)

        raise

    cleanup_clipboard_cache(preserve=[output_path])

    return output_path, detected_format

if wx is not None:
    class ContactGraphFrame(wx.Frame):

        def __init__(self) -> None:

            super().__init__(

                None,

                title="Patient Sequence Contact Graph Builder",

                size=(820, 560),

            )

            panel = wx.Panel(self)

            outer = wx.BoxSizer(wx.VERTICAL)

            title = wx.StaticText(panel, label="Patient Sequence Contact Graph Builder")

            title_font = title.GetFont()

            title_font.SetPointSize(title_font.GetPointSize() + 4)

            title_font.SetWeight(wx.FONTWEIGHT_BOLD)

            title.SetFont(title_font)

            outer.Add(title, 0, wx.LEFT | wx.RIGHT | wx.TOP, 20)

            subtitle = wx.StaticText(

                panel,

                label="JSONL and legacy raw sequence files are detected automatically.",

            )

            outer.Add(subtitle, 0, wx.LEFT | wx.RIGHT | wx.TOP, 20)

            form = wx.FlexGridSizer(rows=4, cols=3, vgap=12, hgap=10)

            form.AddGrowableCol(1, 1)

            self.input_ctrl = wx.TextCtrl(panel)

            input_browse = wx.Button(panel, label="Browse...")

            input_browse.Bind(wx.EVT_BUTTON, self.on_browse_input)

            form.Add(wx.StaticText(panel, label="Input file"), 0, wx.ALIGN_CENTER_VERTICAL)

            form.Add(self.input_ctrl, 1, wx.EXPAND)

            form.Add(input_browse, 0)

            self.output_ctrl = wx.TextCtrl(panel)

            output_browse = wx.Button(panel, label="Browse...")

            output_browse.Bind(wx.EVT_BUTTON, self.on_browse_output)

            form.Add(wx.StaticText(panel, label="Output file"), 0, wx.ALIGN_CENTER_VERTICAL)

            form.Add(self.output_ctrl, 1, wx.EXPAND)

            form.Add(output_browse, 0)

            self.exit_token_ctrl = wx.TextCtrl(panel, value="EXIT")

            form.Add(wx.StaticText(panel, label="EXIT token"), 0, wx.ALIGN_CENTER_VERTICAL)

            form.Add(self.exit_token_ctrl, 1, wx.EXPAND)

            form.AddSpacer(1)

            self.exit_gap_ctrl = wx.TextCtrl(panel)

            form.Add(

                wx.StaticText(panel, label="EXIT gap seconds"),

                0,

                wx.ALIGN_CENTER_VERTICAL,

            )

            form.Add(self.exit_gap_ctrl, 1, wx.EXPAND)

            form.AddSpacer(1)

            outer.Add(form, 0, wx.EXPAND | wx.ALL, 20)

            self.status = wx.StaticText(

                panel,

                label="Select a sequence file, or copy one in Explorer and use Convert Clipboard.",

            )

            outer.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 20)

            outer.AddStretchSpacer(1)

            buttons = wx.BoxSizer(wx.HORIZONTAL)

            self.clipboard_button = wx.Button(panel, label="Convert Clipboard")

            self.clipboard_button.Bind(wx.EVT_BUTTON, self.on_convert_clipboard)

            buttons.Add(self.clipboard_button, 0)

            buttons.AddStretchSpacer(1)

            self.convert_button = wx.Button(panel, label="Convert File")

            self.convert_button.Bind(wx.EVT_BUTTON, self.on_convert_file)

            self.convert_button.SetDefault()

            buttons.Add(self.convert_button, 0)

            close_button = wx.Button(panel, label="Close")

            close_button.Bind(wx.EVT_BUTTON, lambda _event: self.Close())

            buttons.Add(close_button, 0, wx.LEFT, 8)

            outer.Add(buttons, 0, wx.EXPAND | wx.ALL, 20)

            panel.SetSizer(outer)

            self.Centre()

        def _get_options(self) -> tuple[str, float | None]:

            exit_token = self.exit_token_ctrl.GetValue().strip()

            if not exit_token:

                raise ValueError("EXIT token cannot be empty")

            gap_text = self.exit_gap_ctrl.GetValue().strip()

            if not gap_text:

                return exit_token, None

            try:

                gap = float(gap_text)

            except ValueError as exc:

                raise ValueError("EXIT gap seconds must be a number") from exc

            if gap < 0:

                raise ValueError("EXIT gap seconds cannot be negative")

            return exit_token, gap

        def _set_busy(self, busy: bool) -> None:

            self.convert_button.Enable(not busy)

            self.clipboard_button.Enable(not busy)

            if busy and not wx.IsBusy():

                wx.BeginBusyCursor()

            elif not busy and wx.IsBusy():

                wx.EndBusyCursor()

        def _show_error(self, message: str) -> None:

            self.status.SetLabel("Conversion failed.")

            wx.MessageBox(

                message,

                "Conversion error",

                wx.OK | wx.ICON_ERROR,

                self,

            )

        def on_browse_input(self, _event) -> None:

            wildcard = (

                "Sequence files (*.jsonl;*.txt)|*.jsonl;*.txt|"

                "JSON Lines (*.jsonl)|*.jsonl|"

                "Text files (*.txt)|*.txt|"

                "All files (*.*)|*.*"

            )

            with wx.FileDialog(

                self,

                "Choose sequence input",

                wildcard=wildcard,

                style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,

            ) as dialog:

                if dialog.ShowModal() == wx.ID_CANCEL:

                    return

                path = Path(dialog.GetPath())

                self.input_ctrl.SetValue(str(path))

                if not self.output_ctrl.GetValue().strip():

                    self.output_ctrl.SetValue(str(path.with_suffix(".txt")))

                try:

                    fmt = detect_sequence_format(path)

                    label = "JSONL" if fmt == FORMAT_JSONL else "raw sequence"

                    self.status.SetLabel(f"Detected input format: {label}.")

                except Exception as exc:

                    self.status.SetLabel(f"Could not validate input: {exc}")

        def on_browse_output(self, _event) -> None:

            default_path = self.output_ctrl.GetValue().strip()

            default_dir = ""

            default_file = "contact_graph.txt"

            if default_path:

                p = Path(default_path)

                default_dir = str(p.parent)

                default_file = p.name

            with wx.FileDialog(

                self,

                "Choose contact graph output",

                defaultDir=default_dir,

                defaultFile=default_file,

                wildcard="Text files (*.txt)|*.txt|All files (*.*)|*.*",

                style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,

            ) as dialog:

                if dialog.ShowModal() == wx.ID_CANCEL:

                    return

                self.output_ctrl.SetValue(dialog.GetPath())

        def on_convert_file(self, _event) -> None:

            try:

                input_text = self.input_ctrl.GetValue().strip()

                output_text = self.output_ctrl.GetValue().strip()

                if not input_text:

                    raise ValueError("Choose an input file.")

                if not output_text:

                    raise ValueError("Choose an output file.")

                exit_token, gap = self._get_options()

                input_path = Path(input_text).expanduser().resolve()

                output_path = Path(output_text).expanduser().resolve()

                self._set_busy(True)

                self.status.SetLabel("Converting...")

                wx.YieldIfNeeded()

                fmt, rows = convert_to_contact_graph(

                    input_path,

                    output_path,

                    exit_token=exit_token,

                    exit_gap_seconds=gap,

                )

                format_label = "JSONL" if fmt == FORMAT_JSONL else "raw sequence"

                detail = (

                    f"; {rows} JSONL sequence(s) converted through temporary raw format"

                    if rows is not None

                    else ""

                )

                self.status.SetLabel(

                    f"Done. Detected {format_label}{detail}. Saved: {output_path}"

                )

                wx.MessageBox(

                    f"Contact graph created successfully.\n\n{output_path}",

                    "Conversion complete",

                    wx.OK | wx.ICON_INFORMATION,

                    self,

                )

            except Exception as exc:

                self._show_error(str(exc))

            finally:

                self._set_busy(False)

        def on_convert_clipboard(self, _event) -> None:

            try:

                exit_token, gap = self._get_options()

                self._set_busy(True)

                self.status.SetLabel("Reading copied file and converting...")

                wx.YieldIfNeeded()

                output_path, fmt = convert_file_from_clipboard(

                    exit_token=exit_token,

                    exit_gap_seconds=gap,

                )

                format_label = "JSONL" if fmt == FORMAT_JSONL else "raw sequence"

                self.status.SetLabel(

                    f"Done. Detected {format_label}. Converted .txt file is on the clipboard."

                )

                wx.MessageBox(

                    "Conversion complete.\n\n"

                    f"Detected input: {format_label}\n"

                    f"Clipboard file: {output_path.name}\n\n"

                    "Paste the converted .txt file into Windows Explorer with Ctrl+V.",

                    "Clipboard conversion complete",

                    wx.OK | wx.ICON_INFORMATION,

                    self,

                )

            except Exception as exc:

                self._show_error(str(exc))

            finally:

                self._set_busy(False)

    class ContactGraphApp(wx.App):

        def OnInit(self) -> bool:

            cleanup_stale_clipboard_cache_on_startup()

            frame = ContactGraphFrame()

            frame.Show()

            self.SetTopWindow(frame)

            return True

def _nonnegative_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if not __import__("math").isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("must be a finite, non-negative number")
    return number


def main(argv: list[str] | None = None) -> int:
    """Run the GUI by default, or use argparse for noninteractive conversion."""
    parser = argparse.ArgumentParser(
        description="Convert JSONL or raw patient sequences into a contact graph. "
                    "Launches the GUI when no CLI arguments are given."
    )
    parser.add_argument("input", nargs="?", type=Path, help="Input JSONL or raw sequence file")
    parser.add_argument("output", nargs="?", type=Path, help="Output contact-graph .txt file")
    parser.add_argument("-o", "--output", dest="output_option", type=Path,
                        help="Output path (alternative to positional output)")
    parser.add_argument("--exit-token", default="EXIT", help="EXIT marker (default: EXIT)")
    parser.add_argument("--exit-gap-seconds", type=_nonnegative_float,
                        help="Nonnegative EXIT gap in seconds")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--gui", action="store_true", help="Launch the GUI")
    mode.add_argument("--clipboard", action="store_true",
                      help="Convert one file copied in Windows Explorer and put output on clipboard")
    args = parser.parse_args(argv)

    if not args.exit_token:
        parser.error("--exit-token cannot be empty")
    if args.output is not None and args.output_option is not None:
        parser.error("provide output either positionally or with --output, not both")
    if args.clipboard and (args.input is not None or args.output is not None or args.output_option is not None):
        parser.error("--clipboard cannot be combined with input/output paths")
    if args.gui and (args.input is not None or args.output is not None or args.output_option is not None):
        parser.error("--gui cannot be combined with input/output paths")

    if args.gui or (argv is None and len(sys.argv) == 1) or (argv is not None and not argv):
        if wx is None:
            parser.exit(1, "GUI requires wxPython; install it with: pip install wxPython\n")
        app = ContactGraphApp(False)
        app.MainLoop()
        return 0

    try:
        if args.clipboard:
            output_path, fmt = convert_file_from_clipboard(
                exit_token=args.exit_token, exit_gap_seconds=args.exit_gap_seconds
            )
            print(f"Converted {fmt} input; file copied to Windows clipboard: {output_path}")
        else:
            if args.input is None:
                parser.error("input file is required (or use --clipboard or --gui)")
            input_path = args.input.expanduser().resolve()
            output_path = (args.output_option or args.output)
            if output_path is None:
                output_path = input_path.with_name(f"{input_path.stem}_contact_graph.txt")
            output_path = output_path.expanduser().resolve()
            if input_path == output_path:
                parser.error("input and output must be different files")
            if not input_path.is_file():
                parser.error(f"input file does not exist: {input_path}")
            fmt, rows = convert_to_contact_graph(
                input_path, output_path,
                exit_token=args.exit_token, exit_gap_seconds=args.exit_gap_seconds,
            )
            detail = f", {rows} JSONL sequences" if rows is not None else ""
            print(f"Converted {fmt}{detail} -> {output_path}")
    except (OSError, RuntimeError, ValueError, SequenceFormatError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
