# What the person points at

The person selects words or a span in the editor, or stops the playhead. Then the person says "this", "here", "that part" or "from here" in the chat. The page reports what the person sees, and `get_view` gives you the newest report.

- Call `get_view` when a message points at something and does not name a time or a word. `selection` is what the person selected (`start_ms`, `end_ms`, and the `quote` of its words). With no selection, `playhead_ms` is where the person is.
- `fresh` is true when the page reported in the last 120 seconds. Use a fresh view as the place that the person means. Say the quote back in your answer, so a wrong place shows at once.
- When `fresh` is false, the report is old or no editor is open: the person can look at another place now. Do not use it. Ask which part they mean, or call `open_editor`.
- `studio_next` gives a fresh selection in `detail.selection`, so you often have it with no second call.
- The page reports the view with its own tool, set_view. Do not call that tool: you read the view with `get_view`.
- Before you change ops inside the range of a fresh selection, say what you will change there. The person is at work on that part.
