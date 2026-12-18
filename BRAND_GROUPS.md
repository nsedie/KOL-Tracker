# KOL Tracker · Brand and keyword guide

## First launch

Open **KOL Tracker** from the desktop or Start menu. Use **KOL Tracker Offline** to skip the Instagram session check. No login is needed to manage terms, test captions or read saved posts.

New Windows installations include eight brands, 216 terms and 38 exclusions. A fresh source checkout starts with the standard brand defaults. To run the source offline, use `python app.py --offline`. The last valid start and end dates are restored when you reopen the app.

## Upgrading older settings

This section applies only if you have a legacy settings file. The Windows installation stores its copy in `%LOCALAPPDATA%\KOL Tracker\Data`. The source launcher uses the project directory.

**Review brand migration** shows the proposed groups. Read **Migration notes**, review the list, then select **Save**. Cancel leaves the file alone. Reopen **Manage brands & keywords** to finish the review before scanning or changing exclusions.

- Each saved name keeps its spelling and position. Yamaha gets MT15 and R2. Equivalent standalone spellings of those two models are consolidated under Yamaha and recorded in the migration information. Unknown entries remain visible as separate groups.
- KTM and KTM India keep whichever label was saved. If both were already in the list, review and merge them manually if appropriate. If Yamaha was absent, use **Add Yamaha starter set** only if wanted. An empty list stays empty.
- The first migration save makes a byte-for-byte `config.pre-brand-groups-<date>-<time>-<fraction>.json` beside `config.json` before replacing it. It contains settings only. Later launches respect disabled and deleted terms. Exclusions, the vehicle filter and other configuration are retained.
- **Restore** by closing the tracker, saving a copy of the current settings under another name, and copying the dated backup to `config.json` in the same directory. The next launch previews the legacy list again. A parse or save error leaves the existing file in place. Check write access or restore the backup and retry.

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

**Reanalyse saved posts** uses the loaded accounts and chosen dates. It reads only their version 2 files under `user_data/scan_cache`. The separate view shows usable account and post counts. **Scan Audit** distinguishes missing, invalid or unsupported files, no stored posts, skipped records and usable records with zero credits. Coverage is unverified. A stored date range cannot prove that every post was collected. Anything never stored cannot be recovered here. **Back to live report** restores the prior report and its original dates and rules. Save each workbook separately with **Export .xlsx**.

## Read the dashboard and Excel

**Detailed Log** shows one row per creator, post and credited brand. Filter by brand to include model-only references. Search the configured term, observed wording, brand or caption. Select a row and choose **View evidence** or press Enter for the full caption and sources. Double-click opens a validated Instagram link. **Matches only** hides zero-credit rows in Summary Matrix and Scan Audit. Detailed Log already contains only credits. Display filters leave the full report, KPIs and export unchanged.

| Measure | Meaning |
| --- | --- |
| Matched posts | Distinct matched media. A comparison is one post. |
| Brand mentions | Distinct post and brand pairs. Several Yamaha terms still give one Yamaha credit. |
| Creator totals | A collaboration counts once for each observed creator. Shared posts and metrics count once globally, so summing creators can overstate global totals. |
| Hit rate | Matched creator/post pairs divided by scanned creator/post pairs. A missing or zero denominator gives no rate. |
| Engagement | Available likes plus comments. Missing components are flagged. Entirely unavailable totals are blank or a dash. Reposts remain separate. Hidden likes, zero, unknown values and non-video views are distinguished. |

Each export creates a new `IG_Brand_Mentions_*.xlsx` beside the input workbook.

- **Brand Mentions** keeps **Matched Keyword** as the row's parent brand and **All Matched Keywords** as the ordered credited brands. **Brand** and **All Matched Brands** make this explicit. See **Matched Terms**, **Observed Text**, **Match Sources**, **Match Evidence**, **Review Flag** and **Post ID** for the reason. Match Context belongs to the current brand.
- Raw detail metrics repeat for comparisons and collaborations. Sum **Unique Post**, **Unique Brand Mention**, **Views Counted Once** and **Engagement Counted Once** across the full sheet for global totals. Those flags mark the first occurrence, so use **Brand Summary** for creator totals.
- **Brand Summary** has only enabled parent columns in saved order. Total Mentions equals their sum. Unique Matched Posts, Metric Notes and Hit Rate are separate. **Scan Log** retains input statuses and errors. Matches counts brand credits. It also identifies the report mode, dates, rule version, unique matches and hit rate.

## Technical notes

`brand_groups_version = 1` and `brand_groups` are authoritative. The legacy `tracked_keywords` list is generated from enabled reporting names. Stable group and keyword IDs survive renames. `brand_rules.py` builds a local matcher for a revision. `scan_report.py` keeps observations separate from the grouped results. `reporting.py` shares identity, evidence and metric calculations between the dashboard and Excel.

Post identity uses case-sensitive shortcodes, including equivalent Instagram media URL paths, or a media ID. A known media ID can join a shortcode when unambiguous. Without either, each observation gets a separate temporary ID and review flag that survives reapplication. Identical captions alone never merge. Resumed records prefer the fresh observation. Metrics use the first available value in report order, filling gaps from eligible saved values. Explicitly hidden likes stay hidden. Disagreements are flagged.

Run the offline suite with `python -B -m unittest discover -v`. It uses synthetic data and temporary settings. For the standard four-post fixture expect 4 scanned pairs, 3 matched posts, 2 Yamaha credits, 2 KTM credits, 4 total mentions, 75% hit rate, 600 views and 69 engagements.
