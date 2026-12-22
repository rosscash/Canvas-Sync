# Imperial Canvas to Obsidian and Google Drive

This Windows kit runs the same daily sequence as the ESTEEM setup. It checks Canvas for new course exports, updates linked notes and course files in Obsidian, and copies selected Markdown notes to Google Drive for desktop. The automatic task starts at Windows sign-in or unlock and makes one attempt per local calendar day.

## 1. Check Canvas and prepare your folders

1. Sign in to [Imperial Canvas](https://canvas.imperial.ac.uk/) in your browser. Open **Account → Settings → Download Course Content**. Confirm that at least one module has a **Generate ePub**, **Regenerate ePub**, or **Download ePub** control. Copy the address of the export page once you are signed in, along with the exact displayed names of the modules you want. If the ePub option is missing, this kit cannot automate Canvas downloads for that account. An HTML-only Modules export is a different format. See the [Canvas ePub guide](https://community.instructure.com/en/instructure/kb/articles/662895-how-do-i-view-course-content-offline-as-an-epub-file).
2. Extract the whole ZIP to a permanent local folder, for example `C:\Users\YOUR_NAME\Documents\ICL Canvas Sync`. Keep both subfolders together. The Windows task remembers the script’s full path.
3. Install Python 3.10 or later with Python on PATH. Open a new Command Prompt and check `python --version`. Open or create your Obsidian vault. Inside it, create a folder named `02. ICL`. In File Explorer, locate Google Drive for desktop and create an `ICL AI Knowledge Mirror` folder under My Drive, outside the Obsidian vault. Use a Drive location where you’re allowed to store the selected notes.

## 2. Connect Canvas and Google Drive

1. Open `esteem_bridge`. Copy `canvas_config.example.json` in the same folder and name the copy `canvas_config.json`. Edit the copy in Notepad. Set `export_page_url` to the signed-in ePub page, `vault_folder` to the full path of the `02. ICL` folder, and `courses` to the exact module names in quotes, separated by commas. Forward slashes in the Windows paths work as shown in the example. Keep `headless` set to `false`.
2. Run `setup_canvas_windows.bat`. It installs Playwright and its Chromium browser, then opens Canvas. Complete Imperial sign-in and MFA in Chromium if prompted. When you can see the module export list in that Chromium window, return to the console and press Enter. Look for **Canvas export page confirmed**.
3. In `esteem_drive_mirror`, run `configure_drive_mirror_windows.bat`. Enter the path to the **root of your Obsidian vault** and choose the **ICL AI Knowledge Mirror** folder in Google Drive. The default mirror looks under `02. ICL/Canvas` and `06. Knowledge Library`. If you want only coursework, set `enabled` to `false` on the Knowledge Library entry in the generated `drive_mirror_config.json`.
4. Back in `esteem_bridge`, run `configure_mirror_link.bat`. Choose `obsidian_drive_mirror.py` from the neighbouring `esteem_drive_mirror` folder. Check the displayed source and destination, then type `YES`.

## 3. Test once and turn on the daily task

1. In `esteem_bridge`, run `sync_canvas_and_drive_now.bat`. Look for **Canvas exit code: 0** and **Mirror exit code: 0**. Open your vault’s `02. ICL/Canvas` folder and check your course notes. In Drive, look for the Markdown copies under `Canvas Coursework`. Google Drive for desktop uploads them separately.
2. Run `install_daily_canvas_task.bat` once. In Windows Task Scheduler Library, look for **ICL Canvas Daily Sync**. The first Windows sign-in or unlock on a new day starts the automatic run. Complete Imperial SSO or MFA in Chromium if a fresh login is requested. If redirected to the Canvas dashboard after sign-in, open **Account → Settings → Download Course Content** in the same Chromium window and follow the console prompt.
3. For an immediate full run or a same-day retry, use `sync_canvas_and_drive_now.bat`. For a Drive-only check, use `test_drive_mirror_now.bat`. Logs are in `%LOCALAPPDATA%\ICLCanvasScheduler\logs`. The Drive step still runs if Canvas fails, so check both exit codes.

Course files and export snapshots stay in the local vault. The Drive step copies Markdown notes and excludes snapshots, course file folders, and other private or archived folders. The browser profile and configuration files are local to your setup.

