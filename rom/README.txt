Drop updated XTIDE Universal BIOS (.bin) files into this /rom folder.

How AutoXTIDE uses this folder:
1. Over HTTP (e.g., `python3 -m http.server` in the root folder):
   AutoXTIDE automatically detects and loads all `.bin` files from `./rom/`
   (via `./rom/manifest.json` if present, or via directory listing).
2. Directly via file:// (double-clicking autoxtide.html):
   Click "Load /rom Folder" in the top bar (or drag-and-drop this folder onto
   the page) to load the updated ROM set — browsers block silent local folder
   reads over file:// for security.
3. Re-baking into a single HTML file:
   Run `python3 build.py --rom-dir rom` to produce an updated standalone
   `autoxtide.html` with these ROMs embedded inside.
