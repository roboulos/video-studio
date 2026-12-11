// The canvas: the preview drawn as the render makes each frame (the server's picture: canvas shape, margin, corner
// radius, background, crop), and the bar under it: canvas size, crop, background.
import { useEffect, useRef, useState } from "react"
import { CheckIcon, CropIcon, MaximizeIcon, PaletteIcon, RatioIcon, RotateCcwIcon, XIcon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { DropdownMenu, DropdownMenuContent, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu"
import { Kbd } from "@/components/ui/kbd"
import { type Picture, RATIOS, type Ratio, type State, Unread, cameraAt, findAt, latestOf } from "../model"
import { CaptionLayer } from "./Captions"
import type { Derived } from "./Editor"
import type { History } from "./history"
import { PartBoxLayer, type Parts, PictureParts, TextParts, ZoomedPicture } from "./Parts"
import { type Clock, useClock } from "./project"

/** A crop box while the person moves it: parts of the master picture, 0 to 1. */
export type CropBox = { x: number; y: number; w: number; h: number }
export const WHOLE: CropBox = { x: 0, y: 0, w: 1, h: 1 }
/** The smallest side of a crop that the tool takes. */
const MIN_SIDE = 0.1
const CORNERS = [
  { id: "tl", name: "top left", fx: 0, fy: 0 }, { id: "tr", name: "top right", fx: 1, fy: 0 },
  { id: "bl", name: "bottom left", fx: 0, fy: 1 }, { id: "br", name: "bottom right", fx: 1, fy: 1 },
] as const
type Corner = (typeof CORNERS)[number]

/** The box after one corner moves to (px, py), parts of the picture. The opposite corner stays. */
function moveCorner(b: CropBox, c: Corner, px: number, py: number): CropBox {
  const part = (v: number) => Math.min(1, Math.max(0, v))
  const right = b.x + b.w, bottom = b.y + b.h
  const x0 = c.fx === 0 ? Math.min(part(px), right - MIN_SIDE) : b.x
  const x1 = c.fx === 1 ? Math.max(part(px), b.x + MIN_SIDE) : right
  const y0 = c.fy === 0 ? Math.min(part(py), bottom - MIN_SIDE) : b.y
  const y1 = c.fy === 1 ? Math.max(part(py), b.y + MIN_SIDE) : bottom
  return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 }
}

function Badge({ st, d, clk, editsOn }: { st: State; d: Derived; clk: Clock; editsOn: boolean }) {
  const t = useClock(clk, 0.1)
  let name = "", color = ""
  if (d.multiCam) {
    const cam = st.cameras.find((c) => c.id === cameraAt(editsOn ? d.shots : st.shots.length ? st.shots : d.shots, t))
    if (cam) { name = cam.person; color = cam.color }
  } else {
    const wi = findAt(st.words, t, (w) => w.s)
    const v = wi >= 0 && st.words[wi].e + 1.5 > t ? d.people.get(st.words[wi].spk) : undefined
    if (v) { name = v.name; color = v.color }
  }
  if (!name) return null
  return <span className="absolute top-2.5 left-2.5 z-10 inline-flex h-[22px] items-center gap-1.5 rounded-full bg-black/45 px-2.5 text-[11.5px] font-semibold text-white backdrop-blur-md transition-opacity duration-200"><span className="size-[7px] rounded-full" style={{ background: color }} />{name}</span>
}

/** The blur background: a small, blurred copy of the part of the picture that shows, scaled to cover the canvas.
 *  It is drawn again when the video's frame changes. */
function BlurFill({ pic, videoRef, tiles, tile }: { pic: Picture; videoRef: React.RefObject<HTMLVideoElement | null>; tiles: number; tile: number }) {
  const ref = useRef<HTMLCanvasElement>(null)
  const w = Math.max(2, Math.round(pic.w / 16)), h = Math.max(2, Math.round(pic.h / 16))
  useEffect(() => {
    let raf = 0, last = -1
    const loop = () => {
      const c = ref.current, v = videoRef.current
      if (c && v && v.readyState >= 2 && v.currentTime !== last) {
        const g = c.getContext("2d")
        if (g) {
          last = v.currentTime
          const tw = v.videoWidth / tiles
          let sx = tile * tw + pic.crop.x * tw, sy = pic.crop.y * v.videoHeight, sw = pic.crop.w * tw, sh = pic.crop.h * v.videoHeight
          // Cover the canvas: the side of the part that is too long loses its two ends.
          const part = pic.box.w / pic.box.h, canvas = pic.w / pic.h
          if (part > canvas) { const keep = sw * (canvas / part); sx += (sw - keep) / 2; sw = keep }
          else { const keep = sh * (part / canvas); sy += (sh - keep) / 2; sh = keep }
          g.drawImage(v, sx, sy, sw, sh, 0, 0, c.width, c.height)
        }
      }
      raf = requestAnimationFrame(loop)
    }
    raf = requestAnimationFrame(loop)
    return () => cancelAnimationFrame(raf)
  }, [pic, videoRef, tiles, tile])
  return <canvas ref={ref} data-canvas-fill="blur" width={w} height={h} aria-hidden="true" className="absolute inset-0 size-full scale-110 blur-md" />
}

/** The crop box on the whole picture, with one handle in each corner. The layer has the size of the picture, so a
 *  pointer position in it is a part of the picture. A handle moves with the pointer or with the arrow keys. */
function CropLayer({ crop, setCrop }: { crop: CropBox; setCrop: (b: CropBox) => void }) {
  // The corner that the pointer holds, with the distance from the pointer to that corner. The corner keeps the
  // distance while it moves, so it does not jump. "free": the pointer holds no corner.
  const held = useRef<{ c: Corner; dx: number; dy: number } | "free">("free")
  const where = (e: React.PointerEvent<HTMLDivElement>) => { const r = e.currentTarget.getBoundingClientRect(); return { x: (e.clientX - r.left) / r.width, y: (e.clientY - r.top) / r.height } }
  const down = (e: React.PointerEvent<HTMLDivElement>) => {
    const c = CORNERS.find((k) => e.target instanceof HTMLElement && e.target.dataset.cropHandle === k.id)
    // A press that is not on a handle takes no corner.
    if (c === undefined) return
    e.currentTarget.setPointerCapture(e.pointerId)
    const p = where(e)
    held.current = { c, dx: p.x - (crop.x + c.fx * crop.w), dy: p.y - (crop.y + c.fy * crop.h) }
  }
  const move = (e: React.PointerEvent<HTMLDivElement>) => {
    const h = held.current
    if (h === "free") return
    const p = where(e)
    setCrop(moveCorner(crop, h.c, p.x - h.dx, p.y - h.dy))
  }
  const nudge = (c: Corner) => (e: React.KeyboardEvent) => {
    const by = e.shiftKey ? 0.05 : 0.01
    const dx = e.key === "ArrowLeft" ? -by : e.key === "ArrowRight" ? by : 0, dy = e.key === "ArrowUp" ? -by : e.key === "ArrowDown" ? by : 0
    if (dx === 0 && dy === 0) return
    e.preventDefault(); e.stopPropagation()
    setCrop(moveCorner(crop, c, crop.x + c.fx * crop.w + dx, crop.y + c.fy * crop.h + dy))
  }
  const pct = (v: number) => v * 100 + "%"
  return (
    <div className="absolute inset-0 touch-none" onPointerDown={down} onPointerMove={move} onPointerUp={() => { held.current = "free" }} onPointerCancel={() => { held.current = "free" }}>
      <div data-crop-box="" role="group" aria-label="Crop box" className="absolute border border-white shadow-[0_0_0_9999px_rgba(0,0,0,0.55)]" style={{ left: pct(crop.x), top: pct(crop.y), width: pct(crop.w), height: pct(crop.h) }}>
        {CORNERS.map((c) => (
          <button key={c.id} type="button" data-crop-handle={c.id} aria-label={"Crop corner, " + c.name} onKeyDown={nudge(c)}
            className="absolute size-5 rounded-full border-2 border-white bg-white/30 shadow ring-1 ring-black/40 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
            style={{ left: c.fx === 0 ? 2 : undefined, right: c.fx === 1 ? 2 : undefined, top: c.fy === 0 ? 2 : undefined, bottom: c.fy === 1 ? 2 : undefined, cursor: c.fx === c.fy ? "nwse-resize" : "nesw-resize" }} />
        ))}
      </div>
    </div>
  )
}

/** The last frame that the video showed, on a canvas over the video while the video has no frame for the playhead
 *  (a seek that waits for its data). Without it the picture is black in that time: a page test read 0.3 % of lit
 *  pixels while the video was in a seek with readyState 1. The canvas has the place and the size of the video, so
 *  the crop and the zoom act on it also. first is the thumb of the video, for the time before its first frame
 *  (null: a preview of more than one tile, where the thumb has another shape). data-held-frame says if it shows. */
function HeldFrame({ videoRef, first, style }: { videoRef: React.RefObject<HTMLVideoElement | null>; first: string | null; style: React.CSSProperties }) {
  const ref = useRef<HTMLCanvasElement>(null)
  const [holding, setHolding] = useState(false)
  useEffect(() => {
    const v = videoRef.current, c = ref.current
    if (v === null || c === null) return
    let has = false, live = true
    const draw = (from: CanvasImageSource, w: number, h: number) => {
      if (w === 0 || h === 0) return
      const side = Math.min(960, w)
      c.width = side; c.height = Math.round((side * h) / w)
      const g = c.getContext("2d")
      if (g === null) return
      g.drawImage(from, 0, 0, c.width, c.height)
      has = true
    }
    /** The video shows a frame of its own now: keep a copy of it. */
    const keep = () => { if (v.readyState >= 2 && !v.seeking) draw(v, v.videoWidth, v.videoHeight) }
    /** The video has no frame for the playhead: show the copy, when one exists. */
    const wait = () => { if (has) setHolding(true) }
    const shown = () => { if (v.readyState >= 2 && !v.seeking) { setHolding(false); keep() } }
    const events: [string, () => void][] = [["seeking", wait], ["waiting", wait], ["seeked", shown], ["loadeddata", shown], ["canplay", shown], ["timeupdate", keep], ["pause", keep]]
    for (const [name, fn] of events) v.addEventListener(name, fn)
    keep()
    // Before the first frame of the video: the thumb, when the video has shown nothing yet.
    if (first !== null && !has) {
      const img = new Image()
      img.onload = () => { if (live && !has) { draw(img, img.naturalWidth, img.naturalHeight); if (v.readyState < 2 || v.seeking) setHolding(true) } }
      img.src = first
    }
    return () => { live = false; for (const [name, fn] of events) v.removeEventListener(name, fn) }
  }, [videoRef, first])
  return <canvas ref={ref} data-held-frame={holding} aria-hidden="true" className="pointer-events-none absolute inset-y-0 left-0 h-full max-w-none" style={{ ...style, visibility: holding ? "visible" : "hidden" }} />
}

type FrameProps = { st: State; d: Derived; clk: Clock; editsOn: boolean; videoRef: React.RefObject<HTMLVideoElement | null>; src: string
  /** The crop box of the crop mode, or null outside the mode. In the mode the frame shows the whole master picture. */
  crop: CropBox | null; setCrop: (b: CropBox) => void
  /** The timed parts (Parts.tsx): the zooms, blurs, highlights and texts that the preview draws at the playhead. */
  parts: Parts }

export function CanvasFrame({ st, d, clk, editsOn, videoRef, src, crop, setCrop, parts }: FrameProps) {
  const t = useClock(clk, 0.1)
  const preview = st.preview
  if (preview === null) return null
  const tiles = Math.max(1, preview.tiles.length)
  const cam = d.multiCam ? cameraAt(editsOn ? d.shots : st.shots.length ? st.shots : d.shots, t) : ""
  const k = Math.max(0, preview.tiles.indexOf(cam))
  // The shape of the master picture: the project's shape, or the shape of one preview tile when the project has none.
  const shape = st.shape === null || st.shape instanceof Unread ? { w: preview.tileW, h: preview.tileH } : st.shape
  // In the crop mode, and with no picture from the server, the frame is the bare master picture.
  const pic = crop !== null || st.picture === null || st.picture === "bare" || st.picture instanceof Unread ? null : st.picture
  const ratio = pic === null ? shape.w / shape.h : pic.w / pic.h
  const cap = ratio < 1 ? 560 * ratio : 860
  const pct = (v: number) => v * 100 + "%"
  const box = pic === null ? { left: "0%", top: "0%", width: "100%", height: "100%" }
    : { left: pct(pic.box.x / pic.w), top: pct(pic.box.y / pic.h), width: pct(pic.box.w / pic.w), height: pct(pic.box.h / pic.h), borderRadius: pct(pic.radius / pic.box.w) + " / " + pct(pic.radius / pic.box.h) }
  const part = pic === null ? WHOLE : pic.crop
  // The thumb of the video (its first frame), for the time before the video has shown a frame of its own. A clip has
  // no media of its own, and its thumb is the first frame of the whole video, not of the clip: so a clip has none.
  const web = st.web === null || st.web instanceof Unread ? null : st.web
  const thumb = web === null || st.clip !== null ? null : web.origin + "/media/" + encodeURIComponent(st.id) + "/thumb.jpg?token=" + encodeURIComponent(web.token)
  return (
    <div data-canvas-stage="" className="flex min-h-0 w-full flex-1 items-center justify-center" style={{ containerType: "size" }}>
      <div data-canvas-frame="" data-cropping={crop !== null} className="relative overflow-hidden rounded-xl bg-black shadow-[0_18px_50px_rgba(0,0,0,0.18)]"
        style={{ aspectRatio: String(ratio), width: "min(100cqw, calc(100cqh * " + ratio + "), var(--vs-cap, " + cap + "px))", containerType: "size" }}>
        {pic === null ? null : pic.fill === "blur" ? <BlurFill pic={pic} videoRef={videoRef} tiles={tiles} tile={k} /> : <div data-canvas-fill="solid" className="absolute inset-0" style={{ backgroundColor: pic.fill }} />}
        <div data-canvas-picture="" className="absolute overflow-hidden" style={box}>
          {/* The picture after the crop, in the order of the render: the blurs and the highlights on it, then its zoom. */}
          <ZoomedPicture ops={parts.ops} clk={clk} off={crop !== null}>
            <div className="absolute overflow-hidden" style={{ left: pct(-part.x / part.w), top: pct(-part.y / part.h), width: pct(1 / part.w), height: pct(1 / part.h) }}>
              <video ref={videoRef} src={src} playsInline preload="auto" className="absolute inset-y-0 left-0 h-full max-w-none object-fill"
                style={{ width: tiles * 100 + "%", transform: "translateX(" + (-k * 100) / tiles + "%)" }} />
              <HeldFrame videoRef={videoRef} first={tiles === 1 ? thumb : null} style={{ width: tiles * 100 + "%", transform: "translateX(" + (-k * 100) / tiles + "%)" }} />
            </div>
            {crop === null ? <PictureParts ops={parts.ops} clk={clk} w={shape.w * part.w} h={shape.h * part.h} widthPart={pic === null ? 1 : pic.box.w / pic.w} /> : null}
            {/* The selected part: its box or its point, on the picture. */}
            {crop === null ? <PartBoxLayer parts={parts} /> : null}
          </ZoomedPicture>
          {crop !== null ? <CropLayer crop={crop} setCrop={setCrop} /> : null}
        </div>
        {/* The caption of the playhead, while the subtitles are on. The crop mode shows the bare picture. */}
        {crop === null && st.captions !== null && !(st.captions instanceof Unread) && st.captions.on ? <CaptionLayer st={st} captions={st.captions} clk={clk} /> : null}
        {/* The texts of the playhead, over the frame: a zoom does not make them larger. */}
        {crop === null ? <TextParts parts={parts} clk={clk} /> : null}
        <Badge st={st} d={d} clk={clk} editsOn={editsOn} />
      </div>
    </div>
  )
}

/** What each ratio is called in the menu. */
const RATIO_NAME: Record<Ratio, string> = { auto: "Auto, the shape of the video", "16:9": "16:9, wide", "16:10": "16:10, wide", "4:3": "4:3", "1:1": "1:1, square", "4:5": "4:5, tall", "9:16": "9:16, tall" }

type BarProps = { st: State; hist: History; crop: CropBox | null; startCrop: () => void; applyCrop: () => void; resetCrop: () => void; cancelCrop: () => void; openStyle: () => void; fullscreen: () => void }

export function CanvasBar({ st, hist, crop, startCrop, applyCrop, resetCrop, cancelCrop, openStyle, fullscreen }: BarProps) {
  const canvas = latestOf(st.ops, "canvas")
  // No canvas op: the output has the shape of the master, which the tool names "auto".
  const ratio: Ratio = canvas === null ? "auto" : canvas.ratio
  const choose = (v: unknown) => {
    const next = RATIOS.find((r) => r === v)
    if (next === undefined) { toast.error("The menu gave a ratio that this page does not know: " + String(v)); return }
    hist.set("Canvas " + next, "canvas", { ratio: next, note: "Set in the editor" }).catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)))
  }
  return (
    <div role="toolbar" aria-label="Canvas" className="flex h-9 shrink-0 items-center gap-1 rounded-xl bg-card px-1 shadow-sm ring-1 ring-border">
      {crop !== null ? (
        <>
          <span className="px-2 text-xs text-muted-foreground">Drag a corner. {Math.round(crop.w * 100)} % × {Math.round(crop.h * 100)} %</span>
          <Button size="sm" onClick={applyCrop}><CheckIcon />Apply crop <Kbd className="bg-white/15 text-inherit">↵</Kbd></Button>
          <Button size="sm" variant="ghost" onClick={resetCrop}><RotateCcwIcon />Reset</Button>
          <Button size="sm" variant="ghost" onClick={cancelCrop}><XIcon />Cancel <Kbd>Esc</Kbd></Button>
        </>
      ) : (
        <>
          <DropdownMenu>
            <DropdownMenuTrigger render={<Button size="sm" variant="ghost" aria-label={"Canvas size, now " + ratio} />}><RatioIcon />{ratio === "auto" ? "Auto" : ratio}</DropdownMenuTrigger>
            <DropdownMenuContent side="top" align="start" className="w-56">
              <DropdownMenuRadioGroup value={ratio} onValueChange={choose}>
                {RATIOS.map((r) => <DropdownMenuRadioItem key={r} value={r} closeOnClick>{RATIO_NAME[r]}</DropdownMenuRadioItem>)}
              </DropdownMenuRadioGroup>
            </DropdownMenuContent>
          </DropdownMenu>
          <Button size="sm" variant="ghost" onClick={startCrop}><CropIcon />Crop</Button>
          <Button size="sm" variant="ghost" onClick={openStyle}><PaletteIcon />Background</Button>
          <Button size="sm" variant="ghost" onClick={fullscreen}><MaximizeIcon />Fullscreen <Kbd>F</Kbd></Button>
        </>
      )}
      {st.picture === null ? <span role="status" className="px-2 text-xs text-muted-foreground">This studio sent no picture: the preview shows the video with no canvas or background.</span> : null}
      {st.picture instanceof Unread ? <span role="alert" className="px-2 text-xs text-destructive">The picture could not be read: {st.picture.reason}</span> : null}
    </div>
  )
}
