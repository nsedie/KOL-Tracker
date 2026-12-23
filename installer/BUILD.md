# KOL Tracker Windows installer

The single file to distribute is `KOL_Tracker_Setup_x64.exe`. Version 1.1.1 supports Instagram and Facebook, including view counts from the Facebook Reels tab. It installs for the current Windows user. The inner `KOL Tracker.exe` needs the full installed directory. The offline shortcut skips browser session checks. Live scans use Google Chrome and independent profiles for each service.

## Rebuild

Use an isolated 64-bit Windows Python environment. The verified build used Python 3.14.7, PyInstaller 6.22.3, setuptools 84.2.1 and NSIS 3.13. From the project directory with that environment active and makensis.exe on PATH, run the following in PowerShell.

```powershell
python -m pip install -r requirements.txt pyinstaller==6.22.3 setuptools==84.2.1
python -B -m unittest discover -v
.\installer\build.ps1
```

The script also accepts `-Python`, `-MakeNSIS` and `-OutputFolder` paths. Use an existing output folder with no previous setup file of the same name. The script prints the SHA-256 digest and temporary build location. The generated setup is unsigned.

## Release checks

- Review `installer/team-defaults.json` for the intended public brand and exclusion terms. This reviewed starter file is independent of the local working configuration. Never replace it with a working profile or a personal settings file.
- Keep both `user_data` and `facebook_user_data` outside the distribution. The Facebook collector reads the rendered feed. Test with authorized Pages before rollout because different layouts, access restrictions and language settings can change the results. The automated feed tests run on synthetic pages in offline Chrome.
- The spec includes the two artwork files, CTk assets, Patchright driver and runtime dependencies. The packaging script validates required files, rejects common private data paths and makes the uninstall list from the exact release contents.
- Test install and uninstall on a disposable Windows account. Verify the desktop, Start menu and offline shortcuts, the saved date range, and Excel export using synthetic data.
- Program files go under `%LOCALAPPDATA%\Programs\KOL Tracker`. The app seeds settings only on first launch. Updates and uninstall preserve `%LOCALAPPDATA%\KOL Tracker\Data`, including local authentication data. Never distribute that folder.
