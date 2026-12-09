# Dashboard and Debug layout — 9 October 2026

This revision changes CSS and control labels only. Existing v17 behaviour,
telemetry scaling, held-current semantics, permissions and command handling are
preserved. Stylesheet cache version is **10**; JavaScript remains **17**. No
backend/firmware, account, hardware or service changes were made by this task.

## Visual changes

The coordinator's pre-change desktop screenshots showed a large SoC ring/text,
44px unavailable cell extrema and ~30px pack/target values. Debug's first row had
two narrow columns beside an oversized Capacity panel; RTC and the log fell into
narrow columns below, leaving unused space.

- SoC ring now spans 200–240px, with 28–36px text. Pack/target/count values use
  16–20px text; cell extrema use 18–23px. Pack minimum height reduces to 360px.
- Dashboard grid children may shrink without forcing page overflow. Mobile
  metrics use two columns, while cell summary rows keep compact aligned values.
- Debug uses balanced Serial/B-node and Capacity/RTC rows, then a full-width
  serial log. Below 760px the panels stack in the same order.
- Forms align their buttons with inputs; overly long capacity/serial inputs are
  bounded. Port and raw-command inputs now have visible labels, with unchanged
  IDs and existing event bindings.
- Debug controls, RTC value rows and instructions use consistent compact spacing.
  Empty feedback rows disappear; messages reappear when populated.
- Serial log lines wrap within their panel; structured shunt debug retains its
  own scroll area. Long identities/messages cannot force page-width overflow.
  The log has a bounded 45vh/480px height. Recent action results also have a
  bounded scroll area instead of indefinitely pushing the active page downward.
- Styling remains flat, with no new shadows or decorative highlights.

## Validation status

HTML parsing found no duplicate IDs. JavaScript syntax and `git diff --check`
passed. No JavaScript/backend behaviour changed, and no new behaviour tests were
added for these reversible CSS edits. The previous software baseline remains
120 Python / 53 frontend tests, as recorded in the
[current display review](CURRENT_DISPLAY_2026-10-09.md).

The coordinator owns live visual acceptance and reported restoring the existing
LAN backend after reboot and reconnecting the identified Central port, without
configuration writes. Native Chrome QA reported improved Dashboard proportions at 2560px, compact SoC
and extrema, two-column Debug at approximately 1024 CSS pixels and one-column
Debug at approximately 640 CSS pixels. Inputs/buttons fit, long text wrapped and
no visible horizontal overflow was reported; zoom was restored to 100%. These
checks initially used the intermediate three-column desktop layout in CSS v9.
The final two-column/full-width-log layout uses **CSS v10** to avoid reusing that
cached intermediate stylesheet. After a hard reload, the coordinator verified
the final two-column desktop layout: balanced Serial/B-node and Capacity/RTC
rows, full-width log below, aligned command entry and no clipping. Normal zoom
was restored. Final visual acceptance passed.
No new hardware commissioning evidence is claimed. Separately, the coordinator
reported RTC `lost_power` after the host/hub move; this task did not set RTC or
mask its unavailable state.
