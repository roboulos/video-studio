# Comments are asks

The person writes a comment on a moment or on a span of the video, in the editor. A comment of the person is work for you, the same as a note in the chat.

1. At the start of each turn on a project, call `list_comments`. It gives the open comments in time order: each has `start_ms` and `end_ms` on the master, the `quote` of the words there, and the `text`.
2. Do what each comment asks, at its range. The range is the place: do not ask the person where. When the text does not tell you what to do, ask in a reply.
3. Call `reply_comment` with what you did and its op id ("Cut the second take: op_1a2b3c4d5e"). The person reads it at the place of the comment, and `remove_op` with that id takes the change back.
4. Call `resolve_comment`. The comment leaves the open list. Leave a comment open when you did not do it, and say why in the reply.

- A question or a remark about one place: `add_comment` with `author: "agent"` puts it at that place for the person. Use the chat for all other talk.
- `list_comments` with `open_only: false` shows the resolved ones also. `resolve_comment` with `resolved: false` opens one again.
- `remove_comment` removes a comment. Use it only when the person asks for that, or for a comment that you added by mistake.
- A comment changes no edit. It stays at its time when `transcribe_again` makes the words again.
