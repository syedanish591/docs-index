# Video storyboard: 60 to 90 seconds, recorded with QuickTime

Two scenes: Claude Desktop using the tools (about 40 s), then live sync (about 40 s). Record the
screen (File > New Screen Recording), no voice needed; add captions or speak over it afterwards.

## Before you press record (not in the video)

1. Make a throwaway notes folder with two or three of your own notes in it, for example
   `~/Desktop/demo-notes/` with `vacation-policy.md` and `onboarding.md`. Do not use a folder
   with private content: the answers appear on screen and the text goes to Gemini or Groq.
2. Index it into its own database, so the demo does not touch your other indexes:
   `uv run docs-index index ~/Desktop/demo-notes --db ~/Desktop/demo-notes.db`
3. Add the server to Claude Desktop's config
   (`~/Library/Application Support/Claude/claude_desktop_config.json`) and restart Claude Desktop.
   Copy the entry from the README ("Use it from an MCP client") and make the arguments end with
   `serve --db /Users/<you>/Desktop/demo-notes.db --watch --root /Users/<you>/Desktop/demo-notes`
   (absolute paths; `--watch` is what turns live sync on).
4. Check once off-camera that the tools show up (the tools icon in a new chat lists
   `search_documents`, `read_page`, `list_documents`, `get_outline`, `index_status`).
5. Close notifications, hide the Dock, use a light theme, make the text larger (Cmd +), and put
   the notes folder and a text editor side by side on the second half of the screen.

## Scene 1: Claude Desktop with the docs-index tools (about 40 s)

| Time | On screen | Say or caption |
|---|---|---|
| 0:00 | Claude Desktop, new chat, tools icon open showing the five docs-index tools | "docs-index gives Claude five read-only tools over a folder of documents." |
| 0:06 | Type: *"What does our vacation policy say about carrying days over? Use my documents."* | |
| 0:10 | The tool call appears (`search_documents`); expand it briefly so the viewer sees the results have file, page or section, and `untrusted_content: true` | "Search is hybrid: keywords plus vectors. Results carry file and section, and are marked untrusted." |
| 0:20 | Claude's answer with the file and section named | "It answers from the passages it found, and names where." |
| 0:26 | Ask: *"Show me the whole section."* The `read_page` call runs | "`read_page` reads the exact section, so you can check the quote." |
| 0:34 | Ask something not in the notes: *"What is our policy on pets in the office?"* | "If the documents don't say, it says so." |
| 0:40 | Claude says it found nothing relevant | |

## Scene 2: live sync (about 40 s)

| Time | On screen | Say or caption |
|---|---|---|
| 0:42 | Split screen: Claude Desktop on the left, the text editor with `vacation-policy.md` on the right | "The index follows the folder. No re-index command." |
| 0:46 | In Claude, ask again: *"How many vacation days can I carry over?"* Answer shows the old value (for example 5) | "Before: five days." |
| 0:55 | In the editor, change the number to 10, add a sentence ("Carry-over was raised in 2026"), save with Cmd+S | "Now I save a change." |
| 1:00 | Ask Claude: *"Call index_status."* It shows the file as re-indexed (`ready`, queue empty); wait about 2 s after saving first | "The watcher picks it up after a second of quiet." |
| 1:08 | Ask the vacation question again. The new answer (10 days) appears, citing the same file | "Same question, new answer, no restart." |
| 1:15 | Hold on the answer for 3 s, then cut | End card: "github.com/syedanish591/docs-index" |

## Tips

- Do one dry run first; the first tool call in a session can take a few seconds while the server
  loads the model. Cut that wait in QuickTime (Edit > Trim) rather than filling it.
- If Claude Desktop answers from memory instead of calling a tool, say "use my documents" or
  "search my documents" in the prompt.
- Keep the saved change small and obvious (a number), so the before and after are easy to see.
- Export at 1080p. For the README, the GIF is already in `docs/media/demo.gif`; put the video on
  YouTube (unlisted) or in a GitHub release and link it from the README if you want it there.
