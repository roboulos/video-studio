# Mistakes: retakes, false starts, repeats

A mistake is speech that the person said and then replaced. A retake is a line said again. A false start is a sentence that stops and starts again. A repeat is a word or a phrase said twice. You find them, and the person decides on each one. Use this when the person asks to find mistakes, to clean the takes, or to review what to cut.

1. Read each word: `get_transcript` for the whole video. For a long video, pass `start_ms` and `end_ms` and read one part after the other, until you read the last word.
2. Find each retake, false start and repeat. Keep the last good take and mark the earlier one. Do not mark a repeat that the speaker means ("very, very good"). Do not mark a line that another speaker says again as an answer. When you have a doubt, mark it and write the doubt in the reason.
3. Call `propose_cuts` one time, with one entry for each mistake: its `word_indices` (one run of words that follow each other) and its `reason`. A reason has 80 characters or less. It names the kind and what replaces the words: "False start: the sentence starts again", "Repeated word", "Retake: the next line says it again". A proposed cut removes nothing.
4. Tell the person the count, and that the script shows each one with its reason. Say that nothing is cut. In `get_transcript`, a proposed word has a leading `?`, and its line ends with `(proposed <op id>: <reason>)`.
5. Do what the person says. `accept_ops` with the ids makes those cuts. `decline_ops` with the ids removes those proposals, and the words stay. "Accept all" and "reject all" are the same two tools with each id that waits: `list_ops` shows them with the state `proposed`.

- "Cut them all and let me review": call `propose_cuts`, then `accept_ops` with each id that it returned. Tell the person the count, and that `remove_op` with the id of a cut restores it.
- Never apply a mistake cut that the person did not see or ask for. `cut_by_transcript` is for a note that the person gave. It is not for a mistake that you found.
- An accepted cut is in the next export. Offer `start_render`.
