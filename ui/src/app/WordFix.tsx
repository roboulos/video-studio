// The fix of one word of the transcript: the field that stands in place of the word, and the one call that saves
// it. The script and the subtitle list both use them, so a word is fixed in one way.
import { useState } from "react"
import { toast } from "sonner"
import type { State, Word } from "../model"
import type { Added, History } from "./history"

/** Save the fix of the word k through fix_words, as one history entry. The answer says if an op was added.
 *  A refusal of the tool rejects with its sentence: the caller shows it. */
export function saveWordFix(hist: History, projectId: string, st: State, k: number, text: string): Promise<Added> {
  const was = st.words[k]
  return hist.add("Fixed a word", "fix_words", { project_id: projectId, words: [{ index: was.i, text }], note: "Fixed in the editor: “" + was.text + "” reads “" + text + "”" })
    .then((r) => { toast("The word reads “" + text + "”."); return r })
}

/** The field in place of one word: Enter saves the new text, Escape (or a click outside) closes it with no change.
 *  One word stays one word, so an empty text and a text with a space show the reason and save nothing. */
export function WordField({ word, save, close }: { word: Word; save: (text: string) => void; close: () => void }) {
  const [text, setText] = useState(word.text)
  const [reason, setReason] = useState<{ k: "none" } | { k: "shown"; text: string }>({ k: "none" })
  const submit = () => {
    if (text === "") setReason({ k: "shown", text: "A word needs at least one letter." })
    else if (/\s/.test(text)) setReason({ k: "shown", text: "One word stays one word: take the space out." })
    else if (text === word.text) close()
    else save(text)
  }
  return (
    <span className="relative inline-block align-baseline">
      <input data-word-field="" aria-label={"Fix the word " + word.text} aria-invalid={reason.k === "shown"} autoFocus value={text} size={Math.max(2, text.length)} spellCheck={false}
        className="rounded-[3px] bg-background px-0.5 text-[15px] leading-[22px] outline-2 outline-ring select-text"
        onChange={(e) => { setText(e.target.value); setReason({ k: "none" }) }} onFocus={(e) => e.target.select()} onBlur={close}
        onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); submit() } else if (e.key === "Escape") { e.preventDefault(); close() } }} />
      {reason.k === "shown" ? <span role="alert" data-word-reason="" className="absolute top-full left-0 z-20 mt-1 rounded-md bg-popover px-2 py-1 text-xs whitespace-nowrap text-destructive shadow-md ring-1 ring-border">{reason.text}</span> : null}{" "}
    </span>
  )
}
