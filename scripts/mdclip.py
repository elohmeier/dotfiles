"""Render Markdown to HTML and copy it to the clipboard as rich text."""

import os
import platform
import subprocess
import sys

import click
from markdown_it import MarkdownIt

PASTEBOARD_JXA = """ObjC.import("AppKit");
function run(argv) {
  const pb = $.NSPasteboard.generalPasteboard;
  pb.clearContents;
  pb.setStringForType($(argv[0]), "public.html");
  pb.setStringForType($(argv[1]), $.NSPasteboardTypeString);
}"""
POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"


def copy(html: str, text: str) -> None:
    if os.environ.get("WSL_DISTRO_NAME"):
        subprocess.run(
            [
                POWERSHELL,
                "-NoProfile",
                "-Command",
                "[Console]::InputEncoding = [Text.Encoding]::UTF8; Set-Clipboard -AsHtml -Value ([Console]::In.ReadToEnd())",
            ],
            input=html.encode("utf-8"),
            check=True,
        )
    elif platform.system() == "Darwin":
        subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", PASTEBOARD_JXA, html, text],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    elif os.environ.get("WAYLAND_DISPLAY"):
        subprocess.run(
            ["wl-copy", "--type", "text/html"], input=html, text=True, check=True
        )
    else:
        subprocess.run(
            ["xclip", "-selection", "clipboard", "-t", "text/html"],
            input=html,
            text=True,
            check=True,
        )


@click.command()
@click.argument("file", type=click.File(encoding="utf-8"), default="-")
@click.option(
    "--print", "print_", is_flag=True, help="Print the HTML instead of copying it."
)
def main(file, print_: bool) -> None:
    """Copy Markdown from FILE (default: stdin) to the clipboard as rich text."""
    text = file.read()
    body = MarkdownIt("commonmark").enable(["table", "strikethrough"]).render(text)
    html = f'<html><head><meta charset="utf-8"></head><body>{body}</body></html>'
    if print_:
        sys.stdout.write(html)
    else:
        copy(html, text)
