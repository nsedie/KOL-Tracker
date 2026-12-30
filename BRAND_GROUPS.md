# KOL Tracker · Brand and keyword guide

## First launch

Open **KOL Tracker** from the Start menu, or run `python app.py` from the project folder. **KOL Tracker Offline** and `python app.py --offline` skip browser session checks. You can manage terms, test captions and review previously saved posts offline.

## Track Instagram and Facebook together

1. Click **Save blank Excel template**. Fill the first sheet with one creator per row. You may leave either platform blank. Replace these sample entries with your own profiles.

   | Publication | Instagram | Facebook |
   | --- | --- | --- |
   | Example publication | `@demo_rides` | `https://www.facebook.com/demo.rides/` |
   | Example Page | | `https://www.facebook.com/profile.php?id=1234567890123456` |

2. Select **Upload Excel**. Existing lists can also have one profile URL per row in a **Link** column. For bare usernames in a shared column, specify **Instagram** or **Facebook** in a **Platform** column. The default is Instagram. Use a full profile URL for long numeric IDs to avoid Excel rounding.
3. Select **Both**, **Instagram** or **Facebook** under a mixed workbook. Sign in to the selected services in their own Chrome windows. Credentials belong in the appropriate site’s browser window only. Each platform has a separate local profile. Keep the entire installed data directory private at `%LOCALAPPDATA%\KOL Tracker\Data`.
4. Set the dates and keywords, then select **Start Scan**. A creator with both profiles has two separate account rows. The same name, post ID or caption on different platforms does not combine the results.
5. Review **Scan Audit**. Facebook reads visible, dated feed posts from accessible Pages and profiles. English interface labels help identify dates, reactions, comments, shares and views. A partial feed, hidden counts, approximate dates or missing caption text can affect coverage. Check the individual post before relying on a match. The app does not transcribe speech or read text embedded in images.
6. Use **All platforms** above the table to filter the display. **Export .xlsx** saves the full active report. To change the set of accounts after scanning, export first and then choose **Replace**.

When a Facebook Reel has no view count in the feed, the tracker checks the creator’s Reels tab and matches the count by Reel ID. A label like **2.5K** appears as **2,500** in the report. **Review Flag** preserves the rounded label and **Metric Notes** identifies totals that include rounded figures. A missing count stays unavailable unless a previous scan saved a value. An explicit zero counts as zero.

## Upgrading older settings

**Review brand migration** shows the proposed groups. Read **Migration notes**, review the list, then select **Save**. Cancel leaves the file alone. Reopen **Manage brands & keywords** to finish the review before scanning or changing exclusions.

- Each saved name keeps its spelling and position. Yamaha gets MT15 and R2. Equivalent standalone spellings of those two models are consolidated under Yamaha and recorded in the migration information. Unknown entries remain visible as separate groups.
- KTM and KTM India keep whichever label was saved. If both were already in the list, review and merge them manually if appropriate. If Yamaha was absent, use **Add Yamaha starter set** only if wanted. An empty list stays empty.
- The first migration save makes a byte-for-byte `config.pre-brand-groups-<date>-<time>-<fraction>.json` beside `config.json` before replacing it. It contains settings only. Later launches respect disabled and deleted terms. Exclusions, the vehicle filter and other configuration are retained.
- **Restore** by closing the tracker, saving a copy of the current settings under another name, and copying the dated backup to `config.json` in the same directory. The next launch previews the legacy list again. A parse or save error leaves the existing file in place. Check write access or restore the backup and retry.

## Industry profiles

**Industry Profile** in the sidebar holds a separate set of brands, keywords, exclusions, context words and the vehicle filter for each industry. Everything under **Maintain terms** edits the active profile only.

- **+ New** creates an empty profile and opens the brand editor, or copies the current profile if you tick the box. **Rename** and **Delete** act on the active profile. Deleting removes its brands and exclusions for good. The last profile cannot be deleted.
- Switching with a report open offers to reapply the new profile to the collected posts. **No** switches but keeps the visible report until you click **Reapply brand rules**. **Cancel** stays on the current profile.
- **Context Words Filter** keeps only posts that match a keyword and also mention a context word in the caption, hashtags, mentions or tags. Click **Edit words** to change the list, one word or phrase per line. `bank*` also finds longer words such as `banking`. `-power bank` stops that phrase from counting as `bank`. A keyword that contains a context word, such as `bank data leak`, passes by itself. Changing the filter updates the open report, and posts it hides can be recovered by turning it off.
- Profiles are locked during a scan and while it is paused. The report footer and the **Industry Profile** column in **Scan Log** name the profile behind the results.
- **Reset all brands** and **Add Yamaha starter set** appear only in the original 2-wheeler profile.

## Import and export keywords

Both buttons are under **Industry Profile** and act on the current profile. **Export keywords** creates an `.xlsx` file with three sheets.

| Sheet | Columns |
| --- | --- |
| **Keywords** | **Brand** and **Keyword** are required. **Matching**, **Status** and **Brand Status** are optional and default to Auto, On and On. |
| **Excluded Keywords** | One word or phrase per row. |
| **Context Words** | One entry per row, such as `bank*` or `-power bank`. |

- To make your own file, use a sheet with **Brand** and **Keyword** headings in the first row. Include the brand name as a keyword if it should match by itself. Commas separate several keywords in one cell.
- **Add** keeps everything you have and adds what is new. **Replace** makes the current lists match the file. Sheets missing from the file are left alone. Export first if you want a copy, because Replace cannot be undone.
- The preview lists rows it has to skip and why, such as a keyword that already belongs to another brand. Nothing is saved until you choose.
- The file does not include the vehicle filter or the context filter's on or off setting. Importing the first context words into a profile turns that filter on.

## Maintain terms

1. In **Tracked Brands**, choose **Manage brands & keywords**. Select **Yamaha** and paste `MT15, R2` if missing. Press **Enter** or **Add terms**. Shift+Enter starts a new line. You can paste a column from Excel. The count beside a brand is its active keyword count.
2. Select **KTM** (or your saved **KTM India**) and add `Duke 200`. Keep the space. Use **+ New brand** only for a separate reporting column. Each new brand starts with its name as a searchable keyword. The default **Auto** mode works for models and phrases.
3. **Test a caption** uses the draft, current exclusions and vehicle setting. Paste “MT15 vs R2, which one would you buy?” and select **Test**. Expect one Yamaha credit with both terms from the caption. The optional tagged handles field tests structured tags. Testing leaves reports alone.
4. Select **Save**. Pending text stays with its original brand until added or cleared. **Cancel** discards the draft. **Reset all brands** replaces the entire positive draft with the established defaults, including KTM India and the Yamaha starters. It leaves exclusions alone. Review before saving.

Use **Edit** to change a keyword or its optional matching type. **Brand** supports legacy Instagram compounds. **Model** supports bounded codes. **Literal** is stricter about punctuation and separators. **Hashtag** and **Handle** restrict the channel. Disable just the name term to keep the models active. Disabling the group turns all its credits off. Renaming keeps all existing terms and offers the new name as another term.

Equivalent spellings such as MT-15 and MT 15 share one owner, even when disabled. To correct ownership, select the existing keyword, click **Move…** and select the destination. Moving the last term offers removal of its empty source brand. A merge requires confirmation. Search and repeat for other terms.

### Interpreting a match

- MT15, mt 15, MT–15, MT_15, #MT15 and #YamahaMT15 can all support Yamaha. Configure longer variants such as MT15V2 or R2M separately. Standalone R2 counts, including a caption of just “r2”. It does not match R20 or R2M.
- A hit is a candidate reference. Check **Review Flag** for ambiguous short terms, lists with several brands or conflicting metrics. The app does not infer sentiment or the main subject.
- **Excluded Keywords** suppresses the entire post across brands. Use **Show exclusions** to remove individual exclusions. The vehicle filter still suppresses car-only posts. An active, distinctive motorcycle code can help identify a mixed comparison. A bare R2 does not override clear car-only context.

## Update a report

**Live scan.** Upload the creator workbook, choose inclusive UTC dates and scan as usual. The scan holds its starting rules and dates through a pause. Resume to finish or export the partial result. Replacing the workbook starts a new workspace and clears both in-memory reports. Export first if you need to keep one.

**Reapply brand rules** rebuilds the visible report from the in-range records the collector actually returned, including unmatched and previously suppressed records. Saving brand changes offers an immediate update. Choose **No** to keep the visible version, filters and export columns until you reapply. Choose **Cancel** to keep both settings and results unchanged. The footer identifies the rules and shows the before and after counts. Idle exclusion and vehicle changes normally apply immediately. If a brand change is pending you can choose when to apply it. Reapplying does not contact Instagram or change the original scan dates, failures or partial status.

**Reanalyse saved posts** uses the loaded accounts and chosen dates. It reads only their version 2 files under `user_data/scan_cache`. Facebook files are in its separate `facebook` subfolder. The separate view shows usable account and post counts. **Scan Audit** distinguishes missing, invalid or unsupported files, no stored posts, skipped records and usable records with zero credits. Coverage is unverified. A stored date range cannot prove that every post was collected. Anything never stored cannot be recovered here. **Back to live report** restores the prior report and its original dates and rules. Save each workbook separately with **Export .xlsx**.

## Read the dashboard and Excel

**Detailed Log** shows one row per creator, post and credited brand. Filter by brand to include model-only references. Search the configured term, observed wording, brand or caption. Select a row and choose **View evidence** or press Enter for the full caption and sources. Double-click opens a validated Instagram or Facebook link. **Matches only** hides zero-credit rows in Summary Matrix and Scan Audit. Detailed Log already contains only credits. Display filters leave the full report, KPIs and export unchanged.

| Measure | Meaning |
| --- | --- |
| Matched posts | Distinct matched media. A comparison is one post. |
| Brand mentions | Distinct post and brand pairs. Several Yamaha terms still give one Yamaha credit. |
| Creator totals | A collaboration counts once for each observed creator. Shared posts and metrics count once globally, so summing creators can overstate global totals. |
| Hit rate | Matched creator/post pairs divided by scanned creator/post pairs. A missing or zero denominator gives no rate. |
| Engagement | Available Instagram likes or Facebook reactions plus comments. Shares and reposts are separate. Missing components are flagged. Entirely unavailable totals are blank or a dash. |

Each export creates a new workbook beside the input file. Facebook and mixed reports use `Social_Brand_Mentions_*.xlsx`. Instagram reports use `IG_Brand_Mentions_*.xlsx`. The platform and account name stay visible as you scroll in social reports.

- **Brand Mentions** keeps **Matched Keyword** as the row's parent brand and **All Matched Keywords** as the ordered credited brands. **Brand** and **All Matched Brands** make this explicit. See **Matched Terms**, **Observed Text**, **Match Sources**, **Match Evidence**, **Review Flag** and **Post ID** for the reason. Match Context belongs to the current brand.
- Raw detail metrics repeat for comparisons and collaborations. Sum **Unique Post**, **Unique Brand Mention**, **Views Counted Once** and **Engagement Counted Once** across the full sheet for global totals. Those flags mark the first occurrence, so use **Brand Summary** for creator totals.
- **Brand Summary** has only enabled parent columns in saved order. Total Mentions equals their sum. Unique Matched Posts, Metric Notes and Hit Rate are separate. **Scan Log** retains input statuses and errors. Matches counts brand credits. It also identifies the report mode, dates, rule version, unique matches and hit rate.

## Technical notes

`brand_groups_version = 1` and `brand_groups` are authoritative. The legacy `tracked_keywords` list is generated from enabled reporting names. Stable group and keyword IDs survive renames. The active profile's settings stay at the top level of `config.json`. The other profiles are stored in full under `profiles`, and `active_profile` holds the current ID. `brand_rules.py` builds a local matcher for a revision. `scan_report.py` keeps observations separate from the grouped results. `reporting.py` shares identity, evidence and metric calculations between the dashboard and Excel.

Post identity uses case-sensitive shortcodes, including equivalent Instagram media URL paths, or a media ID. A known media ID can join a shortcode when unambiguous. Without either, each observation gets a separate temporary ID and review flag that survives reapplication. Identical captions alone never merge. Resumed records prefer the fresh observation. Metrics use the first available value in report order, filling gaps from eligible saved values. Explicitly hidden likes stay hidden. Disagreements are flagged.

Run the offline suite with `python -B -m unittest discover -v`. It uses synthetic data and temporary settings. For the standard four-post fixture expect 4 scanned pairs, 3 matched posts, 2 Yamaha credits, 2 KTM credits, 4 total mentions, 75% hit rate, 600 views and 69 engagements.
