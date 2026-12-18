# KOL Tracker

A Windows desktop app for reviewing brand and model mentions across a list of Instagram creators and publications.

**[Download the Windows x64 installer](https://github.com/nsedie/KOL-Tracker/releases/latest/download/KOL_Tracker_Setup_x64.exe)** · [All releases](https://github.com/nsedie/KOL-Tracker/releases) · [Operator guide](BRAND_GROUPS.md)

## Install on Windows

1. Download **KOL_Tracker_Setup_x64.exe** from the release page. The automatic source archives are for developers.
2. Run the installer. It includes the Python runtime and installs for the current Windows user. The installer is unsigned, so Windows may show an unknown publisher warning. Check the SHA-256 hash on the release page before running it.
3. Open **KOL Tracker** from the desktop or Start menu. Live scans require Google Chrome, internet access and your own Instagram login.
4. To try the matcher without signing in, open **KOL Tracker Offline** in the Start menu and select **Manage brands & keywords → Test a caption**.

## Try a model-only caption

> MT15 vs R2, which one would you buy?

The starting rules credit **one Yamaha mention on one post**. The row retains both MT15 and R2 as evidence. A comparison such as "R2 vs Duke 200" credits Yamaha and KTM once each.

## Review a creator panel

- Upload an Excel workbook with an Instagram username or profile URL per row. Choose inclusive UTC dates. The last valid date range is remembered locally.
- Add, disable or move model terms under the appropriate brand. The supplied starter set covers eight two-wheeler brands, 216 terms and 38 exclusions.
- Run a scan. Check why a brand was credited in **Detailed Log**, compare creators in **Summary Matrix**, and inspect errors or gaps in **Scan Audit**.
- Use **Reapply brand rules** to find newly matched posts among the collected records. **Reanalyse saved posts** can only read records previously stored on this computer. Historical coverage is unverified.
- Export a fresh three-sheet workbook next to your input file. For global totals use **Unique Post**, **Unique Brand Mention**, **Views Counted Once** and **Engagement Counted Once**. Shared posts can appear in multiple creator rows.

## Data and limitations

A keyword match is a candidate mention. Review ambiguous terms and comparisons manually. The app does not score sentiment. Instagram may change its interface, restrict access, hide metrics or return partial results. Use the app only with authorized accounts and data and follow the platform's terms.

The Windows installation stores settings, browser session data and the local cache under %LOCALAPPDATA%\KOL Tracker\Data. Keep that folder private. Data is local to the Windows user, and uninstalling the app preserves it. No creator panel, session or report is included in the release.

## Developers

The Windows build was tested with 64-bit Python 3.14. Install the packages in [requirements.txt](requirements.txt) in a virtual environment. To run the source without a startup login check, use the following commands from the project root.

    python -m pip install -r requirements.txt
    python app.py --offline

Run the tests with **python -B -m unittest discover -v**. See the [Windows build instructions](installer/BUILD.md) for creating a new installer. The reviewed keyword file in **installer/team-defaults.json** seeds the installed application. The source launcher starts with the standard defaults if it has no local configuration.
