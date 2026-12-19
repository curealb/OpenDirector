from pathlib import Path

app = Path(defines["app"])
format = "ULMO"
filesystem = "APFS"
help_file = Path(defines["background"]).with_name("启动帮助 Help.txt")
files = [str(app), str(help_file)]
symlinks = {"Applications": "/Applications"}

# Keep presentation on the volume. Hiding the app extension adds Finder
# metadata to the signed bundle, which fails strict signature validation.
background = defines["background"]
window_rect = ((150, 150), (700, 478))
icon_locations = {app.name: (190, 147), "Applications": (510, 147), help_file.name: (609, 258)}
icon_size = 90
text_size = 13
show_toolbar = False
show_tab_view = False
show_sidebar = False
show_pathbar = False
show_status_bar = False
