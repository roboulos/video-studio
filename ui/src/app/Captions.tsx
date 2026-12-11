// The subtitles as the page draws them: one component for the text of a caption in a look (the preview and the
// preset tiles use it), and the layer that puts the caption of the playhead on the canvas frame. The look and the
// blocks come from the server (the field captions). The font is Arial, the family that the render burns.
import { type Captions, type CaptionStyle, type State, findAt } from "../model"
import { type Clock, useClock } from "./project"

/** One word of a caption line. active: the look highlights it now. */
export type CaptionWord = { key: string; text: string; active: boolean }

/** The text of a caption in a look. fontSize is a CSS size. As the render does: with a box the text has no
 *  outline, and the box is the colour behind the lines. */
export function CaptionText({ look, lines, fontSize }: { look: CaptionStyle; lines: CaptionWord[][]; fontSize: string }) {
  // The edges of the render (captions.py): the box is 0.18 of the font size around the text, and the outline is
  // 0.07 of it. A CSS stroke lies half inside the letter, so its width is two times the outline.
  const frame: React.CSSProperties = look.box !== null
    ? { backgroundColor: look.box, padding: "0.18em", borderRadius: "0.12em" }
    : look.outline !== null
      ? { backgroundColor: "transparent", WebkitTextStroke: "0.14em " + look.outline, paintOrder: "stroke fill" }
      : { backgroundColor: "transparent" }
  return (
    <div data-caption-text="" style={{ fontFamily: "Arial, Helvetica, sans-serif", fontWeight: 700, fontSize, lineHeight: 1.22, color: look.color, textAlign: "center", whiteSpace: "nowrap",
      textTransform: look.textCase === "upper" ? "uppercase" : "none", ...frame }}>
      {lines.map((line, n) => (
        <div key={n}>
          {line.map((w, j) => <span key={w.key} data-caption-word="" data-active={w.active} style={w.active ? { color: look.highlightColor } : undefined}>{j === 0 ? w.text : " " + w.text}</span>)}
        </div>
      ))}
    </div>
  )
}

/** The two words that each preset tile draws. The second one is the spoken word of a look that highlights it. */
export function PresetSample({ look }: { look: CaptionStyle }) {
  return <CaptionText look={look} fontSize="15px" lines={[[{ key: "make", text: "Make", active: false }, { key: "videos", text: "videos", active: look.wordHighlight }]]} />
}

/** The caption of the playhead on the canvas frame. The server owns the size (captions.font_px): the field
 *  captions gives the pixels of the font on the exported frame, and the page draws the font at that part of the
 *  shown frame's width (the frame is a size container, and 100cqw is its width). A block that the server marks with
 *  a scale is drawn smaller by that part, as the export does. A block shows from its start until it ends or the next one starts.
 *  The spoken word is the last word of the block that has started, as the render highlights it. */
export function CaptionLayer({ st, captions, clk }: { st: State; captions: Captions; clk: Clock }) {
  const t = useClock(clk, 1 / 30)
  const k = findAt(captions.blocks, t, (b) => b.start)
  // No block has started yet, or the last one that started has ended: nothing is said now.
  if (k < 0 || t >= captions.blocks[k].end) return null
  const block = captions.blocks[k]
  const started = block.lines.flat().filter((i) => st.words[i].s <= t)
  const spoken = captions.style.wordHighlight ? started.slice(-1) : []
  const at = captions.style.position
  // The automatic position: centred, with the lower edge 12 % above the lower edge of the frame.
  const place: React.CSSProperties = at === null ? { left: "50%", bottom: "12%", translate: "-50% 0" } : { left: at.x * 100 + "%", top: at.y * 100 + "%", translate: "-50% -50%" }
  return (
    <div data-caption="" className="pointer-events-none absolute z-[5] w-max" style={place}>
      <CaptionText look={captions.style} fontSize={"calc(100cqw * " + captions.fontPart * block.scale + ")"}
        lines={block.lines.map((line) => line.map((i) => ({ key: String(i), text: st.words[i].text, active: spoken.includes(i) })))} />
    </div>
  )
}
