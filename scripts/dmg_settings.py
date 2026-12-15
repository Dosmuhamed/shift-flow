# dmgbuild settings for the ShiftFlow installer window.
# Called from scripts/build-mac.sh:  dmgbuild -s scripts/dmg_settings.py -D app=... -D background=... "<volume>" out.dmg
import os

app = defines.get("app", "dist/ShiftFlow.app")             # noqa: F821  (`defines` is injected by dmgbuild)
background_file = defines.get("background", "dist/dmg-background.tiff")  # noqa: F821
root = os.getcwd()   # build-mac.sh runs from the project root

format = "UDZO"
filesystem = "HFS+"
files = [app]
symlinks = {"Applications": "/Applications"}
icon = os.path.join(root, "shiftflow", "assets", "shiftflow.icns")   # volume icon

background = background_file
show_status_bar = False
show_tab_view = False
show_toolbar = False
show_pathbar = False
show_sidebar = False
default_view = "icon-view"
arrange_by = None
window_rect = ((200, 140), (660, 400))
icon_size = 128
text_size = 13
icon_locations = {
    os.path.basename(app): (170, 190),
    "Applications": (490, 190),
}
