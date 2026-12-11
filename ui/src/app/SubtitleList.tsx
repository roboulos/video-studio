// The subtitle list of the Subs panel: one row for each caption block of the server, with its start time and its
// words. A click on a word goes to it and opens the field of the word fix, the same one that the script uses.
import { useState } from "react"
import { ChevronLeftIcon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { type Captions, type State, clock } from "../model"
import type { History } from "./history"
import { WordField, saveWordFix } from "./WordFix"

type Props = { projectId: string; st: State; captions: Captions; hist: History; seek: (t: number) => void; back: () => void }

export function SubtitleList({ projectId, st, captions, hist, seek, back }: Props) {
  // The word that has its fix field open. "none": no field is open.
  const [fixing, setFixing] = useState<{ k: "none" } | { k: "word"; i: number }>({ k: "none" })
  const closed = () => setFixing({ k: "none" })
  const save = (i: number, text: string) => { saveWordFix(hist, projectId, st, i, text).then(closed).catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e))) }
  return (
    <>
      <div className="flex items-center gap-1">
        <Button size="sm" variant="ghost" className="-ml-2" onClick={back}><ChevronLeftIcon />Back</Button>
        <strong className="font-semibold">Edit subtitles</strong>
      </div>
      <p className="m-0 text-xs text-muted-foreground">Click a word to go to it and to fix its text. Enter saves the text, and Escape leaves it. The times of a word do not change.</p>
      <ol data-subtitle-list="" className="m-0 flex list-none flex-col gap-2.5 p-0">
        {captions.blocks.map((b) => (
          <li key={b.first} data-subtitle-row="" className="flex flex-col gap-0.5">
            <button type="button" data-subtitle-time="" aria-label={"Go to " + clock(b.start, true)} className="self-start font-mono text-[11px] text-muted-foreground hover:text-foreground" onClick={() => seek(b.start)}>{clock(b.start, true)}</button>
            <span className="leading-6">
              {b.lines.flat().map((i) => fixing.k === "word" && fixing.i === i
                ? <WordField key={"fix-" + i} word={st.words[i]} save={(text) => save(i, text)} close={closed} />
                : <button key={i} type="button" data-subtitle-word={i} className="rounded-[3px] px-0.5 text-left hover:bg-muted" onClick={() => { seek(st.words[i].s); setFixing({ k: "word", i }) }}>{st.words[i].text}</button>)}
            </span>
          </li>
        ))}
      </ol>
    </>
  )
}
