"""Typeface shared by both Tk workspaces and their dialogs."""
from tkinter import font


_family = 'Calibri'


def configure_fonts(root):
    global _family
    families = set(font.families(root))
    default = font.nametofont('TkDefaultFont', root=root)
    _family = next((name for name in ('Calibri', 'Segoe UI') if name in families),
                   default.actual('family'))
    for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont'):
        font.nametofont(name, root=root).configure(family=_family, size=10)


def ui_font(size, weight='normal'):
    return _family, size, weight
