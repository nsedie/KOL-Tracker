# KOL Tracker

KOL Tracker turns an Excel list of **Instagram and Facebook** accounts into a campaign report. See which creators mentioned each brand, compare results by platform and open the posts behind the numbers.

The app checks captions, hashtags, `@mentions` and available account tags on posts, Reels and carousels. It groups models by brand, so **MT15** can count for **Yamaha** even when the caption omits the brand name.

**[Download KOL Tracker for Windows x64](https://github.com/nsedie/KOL-Tracker/releases/latest/download/KOL_Tracker_Setup_x64.exe)** · [Release notes and checksum](https://github.com/nsedie/KOL-Tracker/releases/latest) · [First scan](#run-your-first-scan) · [Keyword guide](BRAND_GROUPS.md)

## Install on Windows

Download `KOL_Tracker_Setup_x64.exe`, check its SHA-256 checksum against the release page and run the installer. Follow the prompts to install the app for your Windows account. Python is included. Windows may show an unknown publisher warning because the installer is unsigned.

Open **KOL Tracker** from your desktop or Start menu. Live scans require Google Chrome, internet access and your own login for each platform you choose. To update, close KOL Tracker and run the new installer. Your existing settings, saved posts and browser sessions stay on this PC.

### Try it without signing in

Open **KOL Tracker Offline** from the Start menu. Select **Manage brands & keywords → Test a caption**, paste one of these examples and click **Test**.

| Caption | Expected result with the starter keywords |
| --- | --- |
| `MT15 vs R2, which one would you buy?` | One Yamaha mention. Both models appear in the evidence. |
| `R2 vs Duke 200` | One Yamaha mention and one KTM mention on the same post. |

Each brand counts once per post. Check the context of short terms such as `R2` before reporting a result.

## Run your first scan

### 1. Prepare a creator list

Click **Save blank Excel template** or use the first worksheet of your own workbook. Put one creator on each row. The `Publication` column is optional. Leave a platform blank if you only want to track one account.

| Publication | Instagram | Facebook |
| --- | --- | --- |
| Demo Rides | `@demo_rides` | `https://www.facebook.com/demo.rides/` |
| Demo Garage | `https://www.instagram.com/demo_garage/` | |

Replace the examples with your creators. Use Facebook Page or profile links. Links to individual posts and Reels are skipped. Save as `.xlsx` or `.xls` in a writable folder.

### 2. Load the workbook and sign in

1. Click **Upload Excel** and choose the workbook. For a mixed list, select **Both**, **Instagram** or **Facebook** under the filename. Check **Scan Audit** for duplicates or skipped inputs.
2. Click **Sign in** beside each selected platform. Complete sign-in and any verification in the Chrome window that opens. The app keeps a separate browser profile for each service.

### 3. Set the dates and keywords

- Click **Pick dates**, choose **Last 30 days** or a custom range, then **Apply dates**. The app includes both dates in UTC and remembers your last valid range.
- Open **Manage brands & keywords** to review Yamaha, Bajaj, Hero, Honda, Royal Enfield, Suzuki, TVS and KTM. To add models, select a brand or **+ New brand**, enter the names, click **Add terms**, then **Save**.
- To exclude a topic, enter a phrase such as `giveaway` under **Excluded Keywords** and click **Exclude**. A match removes the **whole post** from the results for every brand. Use **Show exclusions** to review or remove terms. The **2-Wheeler Context Filter** also screens out car-only posts.

### Track more than one industry

Use **Industry Profile** at the top of the sidebar to switch industries. Each profile has its own brands, keywords, exclusions and **2-Wheeler Context Filter** setting. Your original setup is the **Indian 2-Wheelers** profile.

Click **+ New**, name the industry and add its brands. New profiles start empty with the vehicle filter off, or you can start with a copy of the current profile. If a report is open when you switch, choose **Yes** to check the same posts against the new profile without another scan. Dates, sign-ins and the loaded workbook are shared by all profiles. Use **Replace** if the new industry has a different creator list.

To keep a profile on topic, turn on **Context Words Filter** and list words such as `bank` and `UPI`. A post then counts only if it matches a keyword **and** mentions one of those words.

**Export keywords** saves the current profile's brands, keywords, exclusions and context words to Excel, so you can edit or share them. **Import keywords** loads such a file into the current profile. You see what would change first, then choose **Add** or **Replace**. See the [keyword guide](BRAND_GROUPS.md#import-and-export-keywords) for the layout.

### 4. Scan and review

Start with a few accounts and the default settings of **Balanced** speed and **500** under **Max Posts**. Scroll to **Scan Actions** and click **Start Scan**. Follow **Activity Logs** or use **Pause** and **Resume** as needed.

**Max Posts** goes up to **3000** per account, counted from the newest post. Use the higher limits for long date ranges or very active accounts. Facebook loads about one post per scroll, so a scan that reaches 3000 there can take hours per account.

| App view | What to check | Excel sheet |
| --- | --- | --- |
| **Scan Audit** | Check for skipped accounts, errors or incomplete scans before interpreting a zero. | **Scan Log** |
| **Summary Matrix** | Compare creators by brand, matched posts and available engagement. | **Brand Summary** |
| **Detailed Log** | Filter by brand, account or post type. Select a row and click **View evidence** to see the caption and matching terms. | **Brand Mentions** |

**Matches only** hides rows with no matches in **Summary Matrix** and **Scan Audit**. **Detailed Log** already shows only matches. Click **Clear** to reset the filters.

### 5. Export the report

Click **Export .xlsx**. The tracker saves a new workbook beside your input file. Facebook and mixed reports start with `Social_Brand_Mentions_`. Instagram reports start with `IG_Brand_Mentions_`. The export includes the full active report, even if you filtered the screen. Export before replacing the workbook or closing the app.

For campaign totals, sum **Unique Post**, **Unique Brand Mention**, **Views Counted Once** and **Engagement Counted Once** in **Brand Mentions**. These columns avoid counting a shared post or comparison twice.

### Facebook coverage and Reel views

Facebook scans read dated posts visible in the selected Page or profile feed. Use the English interface for date and metric labels. A partial feed can miss posts, so check **Scan Audit** before interpreting a zero.

When a Reel has no view count in the feed, the tracker looks for its ID on the creator’s Reels tab. Excel shows a label like **2.5K** as **2,500**. **Review Flag** records the original rounded label, and **Metric Notes** identifies totals with rounded figures. To refresh missing counts from an earlier version, run a live scan for those dates and export a new workbook.

## Update results without another scan

- **Reapply brand rules** checks the posts already collected in the current report against your latest keywords and exclusions. This can surface previously unmatched posts.
- **Reanalyse saved posts** checks locally saved posts for the loaded accounts and selected dates. A new installation has no saved posts, and older data may be incomplete. Select **Back to live report** to return.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| **Start Scan** is unavailable | Check your login and account count. Return to the live report if you are reviewing saved posts. To start over after all accounts finish, export first, then use **Replace** to reload the workbook. |
| Instagram asks you to sign in again | Choose **Re-login & Resume** and complete verification in Chrome. If you choose **Save & Stop**, use **Export .xlsx** separately to save a workbook. |
| An expected mention is missing | Clear the filters, check **Scan Audit**, then try the caption in **Test a caption**. Review the date range, exclusions and vehicle filter. Words found only in images or spoken audio are outside the scan. |

## Privacy and coverage

Each Windows user signs in separately. Settings, browser sessions and saved posts stay in `%LOCALAPPDATA%\KOL Tracker\Data` and remain there after uninstalling. Keep that folder private. Review reports before sharing them because they can include captions and extra columns from the input workbook.

Use accounts and data you are authorized to access and follow each platform’s terms. Either service may limit access to posts or hide metrics. A keyword match alone cannot establish sentiment or sponsorship.

<details>
<summary>Run from source and build the installer</summary>

The Windows build was tested with 64-bit Python 3.14. In a virtual environment, run these commands from the project root.

```powershell
python -m pip install -r requirements.txt
python app.py --offline
```

Run the tests with `python -B -m unittest discover -v`. See the [Windows build instructions](installer/BUILD.md) and [dependencies](requirements.txt). The installer uses [the starter keyword file](installer/team-defaults.json). A fresh source checkout uses the standard defaults.

</details>

[☕ Buy me a coffee](https://buymeacoffee.com/nsedie)
