# Progress

## 2026-12-22

Session `window-chat-panel-1222-b696` (worker), branch `pool/window-chat-panel-1222-b696`.

**Changed**

- `viewer/chat.js` (new): the panel where Alex talks to Tyr, in `<section id="chat">`, first on the Dispatch tab. It works on the signed-in page only and shows a link on the open page. It long-polls greybeard-dispatch's chat service under `../chat/` while the tab is visible, sends each message under one uuid, shows a waiting question until it closes, and keeps drafts and unfinished answers in `sessionStorage`.
- `viewer/index.html`, `viewer/style.css`: its markup and styles. `viewer/server.py`: `/chat.js` in `ASSETS`, nothing else.
- `viewer/layout_check.py`: `--chat conversation|question|asleep`, with a stand-in for the chat service.
- `viewer/test_chat_panel.py` (new, 35 tests); `viewer/test_app_pages.py`: the test that the section is empty is removed.

**Verified**

- `python3 -B -m unittest discover -s viewer -p FILE`, one process for each of the 30 `viewer/test_*.py` files: 674 tests, 624 pass, 49 skipped, 1 error. The error is `test_public_feed_v6.py` `test_save_and_decode_round_trip_a_v6_file`, which needs a `.tmp` folder at the repository root that a fresh clone lacks. It fails the same way without this change.
- `node --check viewer/chat.js`: exit 0.
- `layout_check.py --chat STATE` serves the page's script and each sample state (checked with `curl`).

**Not verified**: the look in a browser at any width, the panel against the real chat service, a phone, the signed-in route.

**Next** (no issue numbers: `gh` is not installed on this host)

- `viewer/test_public_feed_v6.py:296` should use the default temporary folder.
- greybeard-dispatch `window_chat.py`: `events` ends a long poll for an event, not for a change of state alone, so the panel polls at 2 s or 5 s while a change is due. The two "asleep" cases can be told from other `down` states only by the wording of `reason`; a field for it would be safer.
- A question that arrives while the Dispatch tab is hidden is noticed only when the tab is shown again, because the panel polls only while visible.
