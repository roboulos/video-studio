// The editor's model: the server's editor_state, parsed once at the edge, and the pure functions the views share.

export type Word = { i: number; text: string; s: number; e: number; spk: number; filler: boolean };
export type Shot = { s: number; e: number; cam: string };
/** The canvas ratios of set_canvas, in the order of the menu. "auto" is the shape of the master. */
export const RATIOS = ["auto", "16:9", "16:10", "4:3", "1:1", "4:5", "9:16"] as const;
export type Ratio = (typeof RATIOS)[number];
export const CORNERS = ["none", "regular", "round"] as const;
export type Corners = (typeof CORNERS)[number];
/** s and e are what the page draws (for a cut: the range the render removes; for a split: its moment, two times).
 *  asked is the range as the tool took it, or null for an op with no range (an intro, a canvas): the same range
 *  through the same tool gives the same op id, so a removed op can come back. */
type OpCommon = { id: string; s: number; e: number; asked: [number, number] | null | Unread; source: string; note: string; media: string; added: string };
/** A cut here is an applied cut: it removes its range. Each place that asks "what is cut" reads this kind. */
export type RangeOp = OpCommon & { kind: "cut" | "cover" | "duck" | "prepend" };
/** A cut that waits for the person (the server's cut op in the state "proposed"). It removes nothing, so it has a
 *  kind of its own. s and e are the range that it would remove. reason is why the agent proposed it. */
export type ProposedOp = OpCommon & { kind: "proposed"; reason: string };
export type CanvasOp = OpCommon & { kind: "canvas"; ratio: Ratio };
/** color is null for blur (a blurred copy of the picture has no colour). padding is a part of the canvas's short side. */
export type BackgroundOp = OpCommon & { kind: "background"; type: "blur" | "solid"; color: string | null; padding: number; corners: Corners };
/** The part of the master picture that shows, each number from 0 to 1. */
export type CropOp = OpCommon & { kind: "crop"; x: number; y: number; w: number; h: number };
export type WordOp = OpCommon & { kind: "word"; index: number; text: string };
/** at is master seconds. */
export type SplitOp = OpCommon & { kind: "split"; at: number };
/** An op that this page cannot draw. why is null for a kind that this page does not know, and an Unread (also listed
 *  in State.unread) for a known kind with a field that could not be read. The op stays in the list, so it can go. */
export type UnknownOp = OpCommon & { kind: "unknown"; why: Unread | null };
/** The subtitles: on or off, the preset that the look started from, and the look. The latest one wins. */
export type SubtitlesOp = OpCommon & { kind: "subtitles"; on: boolean; preset: string; style: CaptionStyle };
/** A rectangle of the picture: its top left corner and its size, as parts of the picture (after the crop). */
export type Box = { x: number; y: number; w: number; h: number };
/** The timed parts of the engine (server/effects.py). s and e are master seconds.
 *  A zoom: inside its range the picture shows the part of size 1/scale around the point (x, y). */
export type ZoomOp = OpCommon & { kind: "zoom"; scale: number; x: number; y: number; ease: "smooth" | "cut" };
/** A blur: the box of the picture is blurred, by strength (0.1 to 1). */
export type BlurOp = OpCommon & { kind: "blur"; box: Box; strength: number };
/** A highlight: the picture outside the box is darker by dim (0.1 to 0.95). */
export type HighlightOp = OpCommon & { kind: "highlight"; box: Box; dim: number };
/** A text on the output frame. x and y are its centre, as parts of the frame. size is pixels on a frame 1080 wide.
 *  box is the colour behind the text, or null: the text then has a thin dark outline. */
export type TextOp = OpCommon & { kind: "text"; text: string; preset: string; x: number; y: number; size: number; color: string; box: string | null;
  align: "left" | "center" | "right"; enter: "none" | "fade" };
export type TimedOp = ZoomOp | BlurOp | HighlightOp | TextOp;
export const TIMED_KINDS = ["zoom", "blur", "highlight", "text"] as const;
export function isTimed(o: Op): o is TimedOp { return o.kind === "zoom" || o.kind === "blur" || o.kind === "highlight" || o.kind === "text"; }
/** The limits of the engine for each field that a control of the page sets (server/effects.py and captions.py). */
export const LIMITS = { scale: [1.05, 3.5], strength: [0.1, 1], dim: [0.1, 0.95], size: [24, 300], minBox: 0.02, minSec: 0.2 } as const;
export type Op = RangeOp | ProposedOp | SubtitlesOp | CanvasOp | BackgroundOp | CropOp | WordOp | SplitOp | TimedOp | UnknownOp;
export type OpKind = Op["kind"];
export type Camera = { id: string; person: string; color: string };
export type Render = { id: string; files: Record<string, string>; checks: Record<string, unknown> };
export type Preview = { tiles: string[]; duration: number; source: string; tileW: number; tileH: number } | null;
/** A field that arrived in a shape the page cannot read: kept visible with its path and reason. */
export class Unread { constructor(public path: string, public reason: string) {} }
/** The value when it was read, else null (absent or unreadable; an Unread is also listed in State.unread). */
export function got<T>(v: T | null | Unread): T | null { return v instanceof Unread ? null : v; }

/** background: a step that runs after the project is ready to edit (the full-quality copy of a talk on cameras). */
export type Step = { id: string; label: string; status: "pending" | "working" | "done" | "skipped" | "failed" | "unknown"; detail: string; progress: number; background: boolean };
export type Voice = { name: string; color: string; key: string };
export type State = {
  id: string; name: string; duration: number; cameras: Camera[]; words: Word[]; shots: Shot[]; ops: Op[];
  /** The sentences, from the server (the groups that get_transcript prints): each is [first word index, last word
   *  index]. The page computes no sentence break. null: the server sent none. Unread: they do not fit the words. */
  sentences: [number, number][] | null | Unread;
  renders: Render[]; preview: Preview; mediaUrl: string; peaks: { data: Uint8Array; perSec: number } | null | Unread; unread: string[];
  /** Absent fields are null (a project made before the field existed, or a step not run yet); unreadable ones are Unread. */
  speakers: Record<string, string> | null | Unread; naming: "unnamed" | "named" | "not-tracked" | "unknown"; pipeline: Step[] | null | Unread; suggestions: { fillers: number; pauses: number } | null | Unread;
  shape: { w: number; h: number } | null | Unread; web: { origin: string; token: string } | null | Unread;
  /** What each output frame is, from the server: the canvas draws this. */
  picture: PictureState;
  /** null for a whole video. For a clip: the video that it is a part of, and its range. */
  clip: Clip | null | Unread;
  /** The subtitles: null with no subtitles op, else the switch, the look and the caption blocks from the server. */
  captions: Captions | null | Unread;
  /** What the agent said it is doing (show_plan): each step now, next or done. liveUntil (ms, this page's clock) is when
   *  it stops reading as work in progress: the server's stale_in_s from the moment this state arrived. changedAt (ms,
   *  this page's clock) is when the agent last changed the plan: its age is PLAN_STALE_S minus stale_in_s. null: the
   *  server sent no stale_in_s, so the plan has no age. */
  plan: { items: PlanItem[]; liveUntil: number; changedAt: number | null } | null | Unread;
  /** The comments on the video, resolved ones also, in the order of the server. null: this server sent no such field
   *  (a server before 0.11.0). Unread: the field is no list. A comment that cannot be read is left out and listed in unread. */
  comments: Comment[] | null | Unread;
};

const CAMERA_COLORS = ["#7161e0", "#0f7e5c", "#c04873", "#945d00", "#2a78d6", "#6d6b67"];

/** Parse editor_state. A field that cannot be read is listed in unread by its path; the rest still draws. */
export function parseState(raw: unknown): State {
  const unread: string[] = [];
  const o = (raw ?? {}) as Record<string, any>;
  const num = (v: unknown, path: string, d = 0) => (typeof v === "number" && Number.isFinite(v) ? v : (unread.push(path), d));
  const str = (v: unknown, path: string, d = "") => (typeof v === "string" ? v : (unread.push(path), d));
  const p = o.project ?? {};
  const cameras: Camera[] = (Array.isArray(p.cameras) ? p.cameras : []).map((c: any, k: number) => ({
    id: str(c?.id, `project.cameras[${k}].id`, String(k)), person: str(c?.person, `project.cameras[${k}].person`, `Camera ${k + 1}`),
    color: CAMERA_COLORS[k % CAMERA_COLORS.length],
  }));
  const words: Word[] = (Array.isArray(o.words) ? o.words : []).flatMap((w: any, k: number) =>
    Array.isArray(w) && w.length >= 6
      ? [{ i: w[0], text: String(w[1]), s: num(w[2], `words[${k}][2]`), e: num(w[3], `words[${k}][3]`), spk: num(w[4], `words[${k}][4]`), filler: w[5] === 1 }]
      : (unread.push(`words[${k}]`), []));
  // The words of a clip keep their index in the whole video, and they follow each other. base is the index of the
  // first word of the page's list: 0 for a whole video. A list with a gap cannot be placed, and the page says so.
  const base = words.length > 0 && Number.isInteger(words[0].i) ? words[0].i : 0;
  if (words.some((w, k) => w.i !== base + k)) unread.push("words: the indices do not follow each other");
  const shots: Shot[] = (Array.isArray(o.shots) ? o.shots : []).map((s: any) => ({ s: +s[0], e: +s[1], cam: String(s[2]) }));
  const ops: Op[] = (Array.isArray(o.ops) ? o.ops : []).map((x: any, k: number) => parseOp(x, `ops[${k}]`, unread));
  const pv = o.preview;
  const preview: Preview = pv && Array.isArray(pv.tiles)
    ? { tiles: pv.tiles.map(String), duration: num(pv.duration_sec, "preview.duration_sec"), source: str(pv.source, "preview.source"),
        tileW: num(pv.tile_w, "preview.tile_w", 270), tileH: num(pv.tile_h, "preview.tile_h", 480) } : null;
  /** An optional field: null when the server did not send it (an older project, a step not run yet); an Unread with
   * the reason when it came in a shape this page cannot read. */
  const opt = <T>(v: unknown, path: string, read: (x: any) => T): T | null | Unread => {
    if (v === undefined || v === null) return null;
    if (typeof v !== "object") { unread.push(path); return new Unread(path, `expected an object, got ${typeof v}`); }
    return read(v);
  };
  const stepStates = ["pending", "working", "done", "skipped", "failed"];
  return {
    id: str(p.id, "project.id"), name: str(p.name, "project.name", "Untitled"), duration: num(p.duration, "project.duration"),
    cameras, words, sentences: sentenceGroups(o.sentences, words.length, unread, base), shots, ops, renders: Array.isArray(o.renders) ? o.renders : [], preview,
    mediaUrl: typeof o.media_url === "string" ? o.media_url : "",
    peaks: opt(o.peaks, "peaks", (x) => ({ data: Uint8Array.from(atob(str(x.data, "peaks.data")), (c) => c.charCodeAt(0)), perSec: num(x.per_sec, "peaks.per_sec") })), unread,
    speakers: opt(o.speakers, "speakers", (x) => Object.fromEntries(Object.entries(x).map(([k, v]) => [k, str(v, `speakers.${k}`)]))),
    naming: o.naming === "unnamed" || o.naming === "named" || o.naming === "not-tracked" ? o.naming : "unknown",
    pipeline: opt(o.pipeline, "pipeline", (x: any[]) => x.map((s, k) => ({ id: str(s.id, `pipeline[${k}].id`), label: str(s.label, `pipeline[${k}].label`),
      detail: str(s.detail, `pipeline[${k}].detail`), progress: num(s.progress, `pipeline[${k}].progress`),
      status: stepStates.includes(s.status) ? s.status : "unknown", background: s.background === true }))),
    suggestions: opt(o.suggestions, "suggestions", (x) => ({ fillers: num(x.fillers, "suggestions.fillers"), pauses: num(x.pauses, "suggestions.pauses") })),
    shape: opt(o.shape, "shape", (x) => ("w" in x ? { w: num(x.w, "shape.w"), h: num(x.h, "shape.h") } : null)),
    web: opt(o.web, "web", (x) => ("origin" in x ? { origin: str(x.origin, "web.origin"), token: str(x.token, "web.token") } : null)),
    picture: pictureState(o.picture, unread),
    captions: captionsField(o.captions, words.length, unread, base),
    clip: clipField(o.clip, unread),
    plan: opt(o.agent_plan, "agent_plan", (x) => {
      if (typeof x.unreadable === "string") { unread.push("agent_plan"); return new Unread("agent_plan", x.unreadable) }
      const items = planItems(x.items, unread)
      if (items instanceof Unread) return items
      const at = Date.now()
      // Absent case: no stale_in_s. The plan has no age (changedAt null). num lists the field, and the plan does not read as work.
      const age = typeof x.stale_in_s === "number" && Number.isFinite(x.stale_in_s) ? Math.max(0, PLAN_STALE_S - x.stale_in_s) : null
      return { items, liveUntil: at + num(x.stale_in_s, "agent_plan.stale_in_s") * 1000, changedAt: age === null ? null : at - age * 1000 }
    }),
    comments: commentsField(o.comments, unread),
  };
}

/** One op of editor_state or of list_ops, parsed once. Each kind keeps its own fields. A known kind with a field
 *  that cannot be read becomes an unknown op with the reason (why), listed in unread by its path. */
export function parseOp(x: any, path: string, unread: string[]): Op {
  const num = (v: unknown, at: string, d = 0) => (typeof v === "number" && Number.isFinite(v) ? v : (unread.push(at), d));
  const text = (v: unknown) => (typeof v === "string" ? v : "");
  const common: OpCommon = {
    id: typeof x?.id === "string" ? x.id : (unread.push(path + ".id"), ""),
    s: typeof x?.start === "number" ? x.start : 0, e: typeof x?.end === "number" ? x.end : 0,
    source: text(x?.source), note: text(x?.note), media: text(x?.media), added: text(x?.added),
    asked: askedRange(x, path, unread),
  };
  const bad = (field: string, reason: string): UnknownOp => { unread.push(path + "." + field); return { ...common, kind: "unknown", why: new Unread(path + "." + field, reason) }; };
  const part = (v: unknown) => typeof v === "number" && v >= 0 && v <= 1;
  const kind: unknown = x?.op;
  if (kind === "cut") {
    // editor_state sends the state of each cut. A proposed cut waits for the person and removes nothing.
    if (x.state === "proposed") return typeof x.reason === "string" && x.reason !== "" ? { ...common, kind: "proposed", reason: x.reason } : bad("reason", "a proposed cut with no reason");
    // A cut with another state, or with none (list_ops sends the stored op, which has none), is not drawn as a cut:
    // the page does not guess that it removes something.
    if (x.state !== "applied") return bad("state", "a cut with a state that this page does not know: " + String(x.state));
    // An applied cut draws real: the range the render removes, edges moved out of words.
    return Array.isArray(x.real) ? { ...common, kind, s: num(x.real[0], path + ".real[0]"), e: num(x.real[1], path + ".real[1]") } : bad("real", "an applied cut with no range that the render removes");
  }
  if (kind === "cover" || kind === "duck" || kind === "prepend") return { ...common, kind };
  if (kind === "canvas") {
    const ratio = RATIOS.find((r) => r === x.ratio);
    return ratio === undefined ? bad("ratio", "a canvas ratio that this page does not know: " + String(x.ratio)) : { ...common, kind, ratio };
  }
  if (kind === "background") {
    const corners = CORNERS.find((c) => c === x.corners);
    if (corners === undefined) return bad("corners", "corners that this page does not know: " + String(x.corners));
    if (typeof x.padding !== "number" || x.padding < 0 || x.padding > 0.2) return bad("padding", "expected a padding from 0 to 0.2, got " + String(x.padding));
    if (x.type === "blur") return x.color === undefined || x.color === null ? { ...common, kind, type: "blur", color: null, padding: x.padding, corners } : bad("color", "a blur background with a colour");
    if (x.type !== "solid") return bad("type", "a background type that this page does not know: " + String(x.type));
    return typeof x.color === "string" && /^#[0-9a-fA-F]{6}$/.test(x.color) ? { ...common, kind, type: "solid", color: x.color, padding: x.padding, corners } : bad("color", "expected a colour as #rrggbb, got " + String(x.color));
  }
  if (kind === "crop") {
    for (const f of ["x", "y", "w", "h"]) if (!part(x[f])) return bad(f, "expected a part from 0 to 1, got " + String(x[f]));
    return x.w > 0 && x.h > 0 ? { ...common, kind, x: x.x, y: x.y, w: x.w, h: x.h } : bad("w", "a crop with an empty side");
  }
  if (kind === "word") {
    if (!Number.isInteger(x.index) || x.index < 0) return bad("index", "expected a word index, got " + String(x.index));
    return typeof x.text === "string" ? { ...common, kind, index: x.index, text: x.text } : bad("text", "expected a text, got " + typeof x.text);
  }
  if (kind === "subtitles") {
    if (typeof x.on !== "boolean") return bad("on", "expected true or false, got " + String(x.on));
    if (typeof x.preset !== "string") return bad("preset", "expected a preset id, got " + typeof x.preset);
    const style = captionStyle(x.style, path + ".style");
    if (style instanceof Unread) { unread.push(style.path); return { ...common, kind: "unknown", why: style }; }
    return { ...common, kind, on: x.on, preset: x.preset, style };
  }
  if (kind === "split") return typeof x.at === "number" && Number.isFinite(x.at) ? { ...common, kind, at: x.at, s: x.at, e: x.at } : bad("at", "expected a time in seconds, got " + String(x.at));
  if (kind === "zoom" || kind === "blur" || kind === "highlight" || kind === "text") {
    // A timed part: its range first, then the fields of its kind. Each field is read one time, here.
    const number = (v: unknown, lo: number, hi: number): v is number => typeof v === "number" && Number.isFinite(v) && v >= lo && v <= hi;
    if (typeof x.start !== "number" || !Number.isFinite(x.start) || x.start < 0) return bad("start", "expected a start in seconds, got " + String(x.start));
    if (typeof x.end !== "number" || !Number.isFinite(x.end) || x.end <= x.start) return bad("end", "expected an end after the start, got " + String(x.end));
    const box = (): Box | null => {
      const b = x.box;
      if (typeof b !== "object" || b === null || !number(b.x, 0, 1) || !number(b.y, 0, 1) || !number(b.w, 0, 1) || !number(b.h, 0, 1) || b.w <= 0 || b.h <= 0) return null;
      return { x: b.x, y: b.y, w: b.w, h: b.h };
    };
    if (kind === "zoom") {
      if (!number(x.scale, 1, 100)) return bad("scale", "expected a scale of 1 or more, got " + String(x.scale));
      if (!number(x.x, 0, 1)) return bad("x", "expected a part from 0 to 1, got " + String(x.x));
      if (!number(x.y, 0, 1)) return bad("y", "expected a part from 0 to 1, got " + String(x.y));
      if (x.ease !== "smooth" && x.ease !== "cut") return bad("ease", "an ease that this page does not know: " + String(x.ease));
      return { ...common, kind, scale: x.scale, x: x.x, y: x.y, ease: x.ease };
    }
    if (kind === "blur") {
      const b = box();
      if (b === null) return bad("box", "expected a box of x, y, w and h, each a part of the picture");
      return number(x.strength, 0, 1) ? { ...common, kind, box: b, strength: x.strength } : bad("strength", "expected a strength from 0 to 1, got " + String(x.strength));
    }
    if (kind === "highlight") {
      const b = box();
      if (b === null) return bad("box", "expected a box of x, y, w and h, each a part of the picture");
      return number(x.dim, 0, 1) ? { ...common, kind, box: b, dim: x.dim } : bad("dim", "expected a dim from 0 to 1, got " + String(x.dim));
    }
    const colour = (c: unknown): c is string => typeof c === "string" && /^#[0-9a-fA-F]{6}$/.test(c);
    if (typeof x.text !== "string" || x.text === "") return bad("text", "expected a text, got " + typeof x.text);
    if (typeof x.preset !== "string") return bad("preset", "expected a look id, got " + typeof x.preset);
    if (!number(x.x, 0, 1)) return bad("x", "expected a part from 0 to 1, got " + String(x.x));
    if (!number(x.y, 0, 1)) return bad("y", "expected a part from 0 to 1, got " + String(x.y));
    if (!number(x.size, 1, 2000)) return bad("size", "expected a size in pixels, got " + String(x.size));
    if (!colour(x.color)) return bad("color", "expected a colour as #rrggbb, got " + String(x.color));
    if (x.box !== null && !colour(x.box)) return bad("box", "expected a colour or null, got " + String(x.box));
    if (x.align !== "left" && x.align !== "center" && x.align !== "right") return bad("align", "an align that this page does not know: " + String(x.align));
    if (x.enter !== "none" && x.enter !== "fade") return bad("enter", "an enter that this page does not know: " + String(x.enter));
    return { ...common, kind, text: x.text, preset: x.preset, x: x.x, y: x.y, size: x.size, color: x.color, box: x.box, align: x.align, enter: x.enter };
  }
  return { ...common, kind: "unknown", why: null };
}

/** A smooth zoom goes to its scale in this time and back in this time, or in a third of a shorter zoom (effects.py RAMP_SEC). */
const ZOOM_RAMP_S = 0.4;
/** The scale of a zoom at the master time t, as the render makes it: 1 outside [s, e), the scale inside, and with the
 *  ease "smooth" a smoothstep in and a smoothstep out. */
export function zoomScaleAt(z: { s: number; e: number; scale: number; ease: "smooth" | "cut" }, t: number): number {
  if (t < z.s || t >= z.e) return 1;
  if (z.ease === "cut") return z.scale;
  const ramp = Math.min(ZOOM_RAMP_S, (z.e - z.s) / 3);
  const step = (v: number) => { const u = Math.min(1, Math.max(0, v)); return u * u * (3 - 2 * u); };
  return 1 + (z.scale - 1) * step((t - z.s) / ramp) * step((z.e - t) / ramp);
}
/** The part of the picture that a zoom of this scale shows: 1/scale of each side around the point, moved inside the
 *  picture when the point is near an edge. */
export function zoomPart(scale: number, x: number, y: number): Box {
  const side = 1 / scale;
  const inside = (v: number) => Math.min(1 - side, Math.max(0, v - side / 2));
  return { x: inside(x), y: inside(y), w: side, h: side };
}

/** The latest op of a kind: for a canvas, a background and a crop the latest one wins. null: the project has none. */
export function latestOf<K extends OpKind>(ops: Op[], kind: K): Extract<Op, { kind: K }> | null {
  for (let k = ops.length - 1; k >= 0; k--) { const o = ops[k]; if (o.kind === kind) return o as Extract<Op, { kind: K }>; }
  return null;
}

/** Every frame of the output, in pixels of the canvas: its size, the part of the master that shows (crop, parts of
 *  the master), where that part lies (box), the radius of its corners, and what fills the rest ("blur" or a colour).
 *  The server computes it (editor_state "picture", from picture_of of the render). The page draws it and computes
 *  no layout of its own. */
export type Picture = { w: number; h: number; crop: { x: number; y: number; w: number; h: number }; box: { w: number; h: number; x: number; y: number }; radius: number; fill: string };
/** The picture field of editor_state. "bare": the server says that no op changes the picture, so the output is the
 *  bare master. null: this server sent no such field (a server before 0.10.1). Unread: it came in another shape. */
export type PictureState = Picture | "bare" | null | Unread;

function pictureState(v: unknown, unread: string[]): PictureState {
  if (v === undefined) return null;
  if (v === null) return "bare";
  const bad = (reason: string) => { unread.push("picture"); return new Unread("picture", reason); };
  if (typeof v !== "object") return bad("expected an object, got " + typeof v);
  const o = v as Record<string, unknown>;
  const four = (x: unknown): x is number[] => Array.isArray(x) && x.length === 4 && x.every((n) => typeof n === "number" && Number.isFinite(n));
  if (typeof o.w !== "number" || typeof o.h !== "number" || o.w <= 0 || o.h <= 0) return bad("expected a canvas size, got " + String(o.w) + " x " + String(o.h));
  if (!four(o.crop)) return bad("crop is not 4 numbers");
  if (!four(o.box)) return bad("box is not 4 numbers");
  if (typeof o.radius !== "number") return bad("expected a radius, got " + typeof o.radius);
  if (typeof o.fill !== "string" || (o.fill !== "blur" && !/^#[0-9a-fA-F]{6}$/.test(o.fill))) return bad("expected the fill blur or #rrggbb, got " + String(o.fill));
  if (o.crop[2] <= 0 || o.crop[3] <= 0 || o.box[0] <= 0 || o.box[1] <= 0) return bad("a crop or a box with an empty side");
  return { w: o.w, h: o.h, crop: { x: o.crop[0], y: o.crop[1], w: o.crop[2], h: o.crop[3] }, box: { w: o.box[0], h: o.box[1], x: o.box[2], y: o.box[3] }, radius: o.radius, fill: o.fill };
}

/** The look of the subtitles, as the server stores it (captions.py CaptionStyle). fontSize is pixels on a frame 1080
 *  wide. position is the centre of the caption as parts of the frame, or null: centred, 12 % above the lower edge.
 *  outline and box are a colour, or null for none. */
export type CaptionStyle = { fontSize: number; position: { x: number; y: number } | null; textCase: "as_spoken" | "upper"; color: string; outline: string | null; box: string | null;
  wordHighlight: boolean; highlightColor: string; grouping: "chunked" | "single_word"; lines: 1 | 2 | 3 };
/** One caption: the words first..last, on screen from start to end (master seconds), in lines of word indices. */
export type CaptionBlock = { first: number; last: number; start: number; end: number; lines: number[][]; scale: number };
/** The field captions of editor_state. The blocks stay when on is false. */
export type Captions = { on: boolean; preset: string; style: CaptionStyle; blocks: CaptionBlock[];
  /** The size of the font as a part of the frame's width, from the server's font_px and frame. */
  fontPart: number };
/** A clip: a project that is a part of another video. of is the id of that video, start and end are seconds of its
 *  master, and title is the clip's title or null. */
export type Clip = { of: string; start: number; end: number; title: string | null };

/** The field clip of editor_state: null for a whole video. A value in another shape is Unread with its reason. */
function clipField(v: unknown, unread: string[]): Clip | null | Unread {
  if (v === undefined || v === null) return null;
  const bad = (reason: string) => { unread.push("clip"); return new Unread("clip", reason); };
  if (typeof v !== "object") return bad("expected an object, got " + typeof v);
  const o = v as Record<string, unknown>;
  if (typeof o.of !== "string" || o.of === "") return bad("expected the id of the parent video, got " + String(o.of));
  if (typeof o.start !== "number" || typeof o.end !== "number" || !(o.end > o.start) || o.start < 0) return bad("expected a start and a later end, got " + String(o.start) + " and " + String(o.end));
  if (o.title !== null && typeof o.title !== "string") return bad("expected a title or null, got " + typeof o.title);
  return { of: o.of, start: o.start, end: o.end, title: o.title };
}

/** The part of the master that the page shows and plays, as [start, end] in master seconds: the range of a clip,
 *  or the whole video. A clip that could not be read shows the whole video, and the page names the reason. */
export function visibleRange(st: State): [number, number] {
  if (st.clip === null || st.clip instanceof Unread) return [0, st.duration];
  return [st.clip.start, Math.min(st.clip.end, st.duration)];
}

/** The length of what the page shows, in seconds of the output: the visible range less the cuts inside it. */
export function visibleLength(st: State, cuts: [number, number][]): number {
  const [lo, hi] = visibleRange(st);
  return toOutput(cuts, hi) - toOutput(cuts, lo);
}

/** Read one subtitle style (of the field captions, or of a preset). A part that cannot be read gives an Unread. */
export function captionStyle(v: unknown, path: string): CaptionStyle | Unread {
  const bad = (field: string, reason: string) => new Unread(path + "." + field, reason);
  if (typeof v !== "object" || v === null) return new Unread(path, "expected a style, got " + typeof v);
  const o = v as Record<string, unknown>;
  const colour = (c: unknown): c is string => typeof c === "string" && /^#[0-9a-fA-F]{6}$/.test(c);
  if (typeof o.font_size !== "number" || !Number.isFinite(o.font_size) || o.font_size <= 0) return bad("font_size", "expected a size, got " + String(o.font_size));
  let position: CaptionStyle["position"];
  if (o.position === null) position = null;
  else {
    const p = o.position as { x?: unknown; y?: unknown } | undefined;
    if (typeof p !== "object" || typeof p.x !== "number" || typeof p.y !== "number") return bad("position", "expected x and y, or null");
    position = { x: p.x, y: p.y };
  }
  if (o.text_case !== "as_spoken" && o.text_case !== "upper") return bad("text_case", "a case that this page does not know: " + String(o.text_case));
  if (!colour(o.color)) return bad("color", "expected a colour as #rrggbb, got " + String(o.color));
  if (o.outline !== null && !colour(o.outline)) return bad("outline", "expected a colour or null, got " + String(o.outline));
  if (o.box !== null && !colour(o.box)) return bad("box", "expected a colour or null, got " + String(o.box));
  if (typeof o.word_highlight !== "boolean") return bad("word_highlight", "expected true or false, got " + String(o.word_highlight));
  if (!colour(o.highlight_color)) return bad("highlight_color", "expected a colour as #rrggbb, got " + String(o.highlight_color));
  if (o.grouping !== "chunked" && o.grouping !== "single_word") return bad("grouping", "a grouping that this page does not know: " + String(o.grouping));
  if (o.lines !== 1 && o.lines !== 2 && o.lines !== 3) return bad("lines", "expected 1, 2 or 3 lines, got " + String(o.lines));
  return { fontSize: o.font_size, position, textCase: o.text_case, color: o.color, outline: o.outline, box: o.box, wordHighlight: o.word_highlight, highlightColor: o.highlight_color, grouping: o.grouping, lines: o.lines };
}

/** The field captions of editor_state: null when the project has no subtitles op. Each block must name words that
 *  exist. An unreadable part makes the whole field Unread with its reason: the page then draws no caption. */
function captionsField(v: unknown, count: number, unread: string[], base: number): Captions | null | Unread {
  if (v === undefined || v === null) return null;
  const bad = (u: Unread) => { unread.push(u.path); return u; };
  if (typeof v !== "object") return bad(new Unread("captions", "expected an object, got " + typeof v));
  const o = v as Record<string, unknown>;
  if (typeof o.on !== "boolean") return bad(new Unread("captions.on", "expected true or false, got " + String(o.on)));
  if (typeof o.preset !== "string") return bad(new Unread("captions.preset", "expected a preset id, got " + typeof o.preset));
  const style = captionStyle(o.style, "captions.style");
  if (style instanceof Unread) return bad(style);
  if (!Array.isArray(o.blocks)) return bad(new Unread("captions.blocks", "expected a list, got " + typeof o.blocks));
  // The size of the font is the server's (captions.font_px is the one owner of the rule): font_px pixels on the
  // exported frame, which is frame.w wide. The page draws the font at that part of the shown frame's width.
  const frame = o.frame as { w?: unknown } | null | undefined;
  if (typeof frame !== "object" || frame === null || typeof frame.w !== "number" || frame.w <= 0) return bad(new Unread("captions.frame", "expected the width of the exported frame"));
  if (typeof o.font_px !== "number" || o.font_px <= 0) return bad(new Unread("captions.font_px", "expected the pixels of the font, got " + String(o.font_px)));
  const blocks: CaptionBlock[] = [];
  for (const [k, b] of o.blocks.entries()) {
    const at = "captions.blocks[" + k + "]";
    // A word index of the server, as a place in the page's list of words (see sentenceGroups for base).
    const word = (i: unknown) => Number.isInteger(i) && (i as number) - base >= 0 && (i as number) - base < count;
    if (typeof b !== "object" || b === null || !word(b.first) || !word(b.last) || typeof b.start !== "number" || typeof b.end !== "number") return bad(new Unread(at, "expected first, last, start and end"));
    if (!Array.isArray(b.lines) || !b.lines.every((l: unknown) => Array.isArray(l) && l.every(word))) return bad(new Unread(at + ".lines", "expected lines of word indices"));
    const placed = { first: b.first - base, last: b.last - base, start: b.start, end: b.end, lines: (b.lines as number[][]).map((l) => l.map((i) => i - base)) };
    // A block with a line that is wider than the frame allows carries a scale under 1. A block that fits has no
    // such key, and is drawn at the size of the look.
    if (b.scale === undefined) blocks.push({ ...placed, scale: 1 });
    else if (typeof b.scale === "number" && b.scale > 0 && b.scale <= 1) blocks.push({ ...placed, scale: b.scale });
    else return bad(new Unread(at + ".scale", "expected a scale from 0 to 1, got " + String(b.scale)));
  }
  return { on: o.on, preset: o.preset, style, blocks, fontPart: o.font_px / frame.w };
}

/** The sentence of a tool's refusal, as the person reads it. Two parts of the text are the envelope of the call and
 *  not the sentence: the MCP SDK puts "Error executing tool <name>: " before the text of an error that is no
 *  ToolError, and some refusals of the server start with "<name>: ". The name of a tool means nothing to the
 *  person. host.ts calls this for each failed tool call, so each toast of a tool error shows the sentence only. */
export function toolSentence(tool: string, text: string): string {
  const envelope = "Error executing tool " + tool + ": ";
  const inner = text.startsWith(envelope) ? text.slice(envelope.length) : text;
  const own = tool + ": ";
  const sentence = inner.startsWith(own) ? inner.slice(own.length) : inner;
  // An error with no text: the person still learns which act failed.
  if (sentence.trim() === "") return "The tool " + tool + " failed and gave no reason.";
  return sentence;
}

/** The ready request for Claude about a part of the video: the project, the times (master), and the words of the
 *  part, at most 400 characters of them. A part with no words has no quote. The person writes what they want after it. */
export function partRequest(st: State, projectId: string, from: number, to: number, said: Word[]): string {
  const head = "About the Video Studio project “" + st.name + "” (project_id " + projectId + "), from " + clock(from, true) + " to " + clock(to, true) + ": ";
  if (said.length === 0) return head;
  return head + "“" + said.map((w) => w.text).join(" ").slice(0, 400) + "”. ";
}

/** The sentence groups of editor_state: pairs of word indices, in order, that together hold each word one time.
 *  null when the server sent none. An Unread with its reason when a group is not such a pair: the script then shows
 *  the reason, and draws no sentence that the server did not give. */
function sentenceGroups(v: unknown, count: number, unread: string[], base: number): [number, number][] | null | Unread {
  if (v === undefined || v === null) return null
  const bad = (reason: string) => { unread.push("sentences"); return new Unread("sentences", reason) }
  if (!Array.isArray(v)) return bad("expected a list, got " + typeof v)
  const out: [number, number][] = []
  let next = 0
  for (const [k, g] of v.entries()) {
    if (!Array.isArray(g) || g.length !== 2 || !Number.isInteger(g[0]) || !Number.isInteger(g[1])) return bad("sentences[" + k + "] is not [first, last]")
    // The server names a word by its index in the whole video. The page's list of words starts at base (0 for a
    // whole video, the first word of the part for a clip), so a place in that list is the index less base.
    const first = g[0] - base, last = g[1] - base
    if (first !== next || last < first || last >= count) return bad("sentences[" + k + "] does not continue the " + count + " words in order")
    out.push([first, last])
    next = last + 1
  }
  if (next !== count) return bad("the sentences hold " + next + " of " + count + " words")
  return out
}

/** The range of an op as the tool took it. An op with no start and no end (an intro) has no range: null. A range in
 *  another shape is an Unread with its reason, listed in unread: undo cannot bring that op back after a removal. */
function askedRange(x: any, path: string, unread: string[]): [number, number] | null | Unread {
  if (x?.start === undefined && x?.end === undefined) return null
  if (typeof x.start === "number" && typeof x.end === "number") return [x.start, x.end]
  unread.push(path + ".start")
  return new Unread(path + ".start", "expected start and end as numbers, got " + typeof x.start + " and " + typeof x.end)
}

/** The server calls a plan stale this many seconds after its last change (server/studio_mcp.py PLAN_STALE_S), and
 *  it sends the seconds that are left as stale_in_s. So the age of a plan is this number minus stale_in_s. The page
 *  test of the pill holds the two numbers together: with another number on the server, a new plan does not read as new. */
const PLAN_STALE_S = 600;

/** One step of the agent's plan. state "unknown": a state that this page does not know. range is the part of the
 *  video that the step works on (master seconds): null for a step with no part ("Export"), an Unread (also listed in
 *  State.unread) when start and end came in another shape. */
export type PlanItem = { label: string; note: string; state: "now" | "next" | "done" | "unknown"; range: { s: number; e: number } | null | Unread };

/** The agent's plan steps, or an Unread when items is not a list. A step that cannot be read is listed in unread by
 *  its path and left out, as words are; the rest draw. */
function planItems(v: unknown, unread: string[]): PlanItem[] | Unread {
  if (!Array.isArray(v)) { unread.push("agent_plan.items"); return new Unread("agent_plan.items", "expected a list, got " + typeof v) }
  const out: PlanItem[] = []
  v.forEach((it: any, k: number) => {
    const at = "agent_plan.items[" + k + "]"
    if (!it || typeof it.label !== "string" || typeof it.note !== "string") { unread.push(at); return }
    const state = it.state === "now" || it.state === "next" || it.state === "done" ? it.state : "unknown"
    out.push({ label: it.label, note: it.note, state, range: planRange(it, at, unread) })
  })
  return out
}

/** The range of a plan step. Absent case: the step has no start and no end, so it has no range. */
function planRange(it: { start?: unknown; end?: unknown }, at: string, unread: string[]): PlanItem["range"] {
  if (it.start === undefined && it.end === undefined) return null
  const time = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v)
  if (time(it.start) && time(it.end) && it.end >= it.start) return { s: it.start, e: it.end }
  const field = time(it.start) ? "end" : "start"
  unread.push(at + "." + field)
  return new Unread(at + "." + field, "expected start and end in seconds, got " + String(it.start) + " and " + String(it.end))
}

/** The id of a comment, as the server makes it: "c_" and 10 hex digits. Its own type, so no other id goes in its place. */
export type CommentId = string & { readonly __id: "comment" };
export function commentId(v: unknown): CommentId | null {
  return typeof v === "string" && /^c_[0-9a-f]{10}$/.test(v) ? (v as CommentId) : null;
}
/** Who wrote a comment or a reply. "unknown": an author that this page does not know. */
export type Author = "person" | "agent" | "unknown";
export type Reply = { author: Author; text: string; at: string };
/** A comment on a span of the video, or on one moment (s equal to e), in master seconds. quote is the words there. */
export type Comment = { id: CommentId; s: number; e: number; quote: string; text: string; author: Author; resolved: boolean; replies: Reply[]; added: string };

/** The field comments of editor_state. Each comment is read one time here. */
function commentsField(v: unknown, unread: string[]): Comment[] | null | Unread {
  // Absent case: a server before 0.11.0 sends no comments.
  if (v === undefined || v === null) return null
  if (!Array.isArray(v)) { unread.push("comments"); return new Unread("comments", "expected a list, got " + typeof v) }
  const author = (a: unknown): Author => (a === "person" || a === "agent" ? a : "unknown")
  const out: Comment[] = []
  v.forEach((c: any, k: number) => {
    const at = "comments[" + k + "]"
    const bad = (field: string) => { unread.push(at + "." + field) }
    if (typeof c !== "object" || c === null) { unread.push(at); return }
    const id = commentId(c.id)
    if (id === null) return bad("id")
    if (typeof c.start !== "number" || !Number.isFinite(c.start) || c.start < 0) return bad("start")
    if (typeof c.end !== "number" || !Number.isFinite(c.end) || c.end < c.start) return bad("end")
    if (typeof c.text !== "string") return bad("text")
    if (typeof c.quote !== "string") return bad("quote")
    if (typeof c.resolved !== "boolean") return bad("resolved")
    if (!Array.isArray(c.replies) || !c.replies.every((r: any) => typeof r === "object" && r !== null && typeof r.text === "string")) return bad("replies")
    out.push({ id, s: c.start, e: c.end, quote: c.quote, text: c.text, author: author(c.author), resolved: c.resolved, added: typeof c.added === "string" ? c.added : "",
      replies: c.replies.map((r: any) => ({ author: author(r.author), text: r.text, at: typeof r.at === "string" ? r.at : "" })) })
  })
  return out
}

/** What the editor says about the agent's plan at time now (ms): none shown, a shape this page cannot read, the plan
 *  the agent is on (live, until its time runs out), or its last plan (every step done, or no update for too long). */
export type PlanStatus =
  | { k: "none" }
  | { k: "unread"; reason: string }
  | { k: "live"; items: PlanItem[]; until: number }
  | { k: "last"; items: PlanItem[] };

export function planStatus(p: State["plan"], now: number): PlanStatus {
  if (p === null) return { k: "none" };
  if (p instanceof Unread) return { k: "unread", reason: p.reason };
  const open = now < p.liveUntil && p.items.some((x) => x.state !== "done");
  return open ? { k: "live", items: p.items, until: p.liveUntil } : { k: "last", items: p.items };
}

/** Merged, sorted cut intervals (master seconds). */
export function cutsOf(st: State): [number, number][] {
  const c = st.ops.filter((o) => o.kind === "cut").map((o) => [o.s, o.e] as [number, number]).sort((a, b) => a[0] - b[0]);
  const out: [number, number][] = [];
  for (const [s, e] of c) {
    const last = out[out.length - 1];
    if (last && s <= last[1] + 1e-3) last[1] = Math.max(last[1], e);
    else out.push([s, e]);
  }
  return out;
}

/** The edits of the project: each op but a proposed cut, which is no edit until the person accepts it. */
export function editsOf(st: State): Op[] {
  return st.ops.filter((o) => o.kind !== "proposed");
}

/** The cuts that wait for the person, in the order of time. */
export function proposalsOf(st: State): ProposedOp[] {
  return st.ops.flatMap((o) => (o.kind === "proposed" ? [o] : [])).sort((a, b) => a.s - b.s);
}

/** The words of a proposal, as [first index, last index]: each word whose middle lies in its range. null: no word
 *  lies there (the transcript was made again after the proposal). */
export function proposalWords(words: Word[], p: ProposedOp): [number, number] | null {
  const inside = words.flatMap((w, k) => ((w.s + w.e) / 2 >= p.s && (w.s + w.e) / 2 < p.e ? [k] : []));
  return inside.length === 0 ? null : [inside[0], inside[inside.length - 1]];
}

/** A proposal with its words (first and last word index). */
export type Proposal = { op: ProposedOp; from: number; to: number };
/** The proposals of the project in the order of time, in two lists. placed: those with words. lost: those whose
 *  range holds no word now (the transcript was made again after the agent proposed them). The Cut panel counts the
 *  lost ones too, so the person can decline them. */
export function proposals(st: State): { placed: Proposal[]; lost: ProposedOp[] } {
  const placed: Proposal[] = [], lost: ProposedOp[] = [];
  for (const op of proposalsOf(st)) {
    const ws = proposalWords(st.words, op);
    if (ws === null) lost.push(op);
    else placed.push({ op, from: ws[0], to: ws[1] });
  }
  return { placed, lost };
}

/** The proposal that the review goes to after an act on op: the next one in time, and after the last one the
 *  first. "none": op is the only proposal with words, so the review ends. */
export function proposalAfter(placed: Proposal[], op: ProposedOp): Proposal | "none" {
  const rest = placed.filter((p) => p.op.id !== op.id);
  if (rest.length === 0) return "none";
  const later = rest.filter((p) => p.op.s >= op.s);
  return later.length > 0 ? later[0] : rest[0];
}

/** The camera each moment shows: the master's shots, with cover ops on top (the latest op wins). */
export function effectiveShots(st: State): Shot[] {
  let shots = st.shots.length ? st.shots.map((x) => ({ ...x })) : [{ s: 0, e: st.duration, cam: st.cameras[0]?.id ?? "A" }];
  for (const op of st.ops) {
    if (op.kind !== "cover" || op.e <= op.s) continue;
    const next: Shot[] = [];
    for (const sh of shots) {
      if (sh.e <= op.s || sh.s >= op.e) { next.push(sh); continue; }
      if (sh.s < op.s) next.push({ s: sh.s, e: op.s, cam: sh.cam });
      if (sh.e > op.e) next.push({ s: op.e, e: sh.e, cam: sh.cam });
    }
    next.push({ s: op.s, e: op.e, cam: op.source });
    shots = next.sort((a, b) => a.s - b.s);
  }
  const merged: Shot[] = [];
  for (const sh of shots) {
    const last = merged[merged.length - 1];
    if (last && last.cam === sh.cam && Math.abs(last.e - sh.s) < 1e-3) last.e = sh.e;
    else merged.push({ ...sh });
  }
  return merged;
}

/** Index of the last item whose start is <= t (items sorted by start), or -1. */
export function findAt<T>(items: T[], t: number, start: (x: T) => number): number {
  let lo = 0, hi = items.length - 1, ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (start(items[mid]) <= t) { ans = mid; lo = mid + 1; } else hi = mid - 1;
  }
  return ans;
}

export function cameraAt(shots: Shot[], t: number): string {
  const k = findAt(shots, t, (x) => x.s);
  return k >= 0 ? shots[k].cam : shots[0]?.cam ?? "A";
}

/** The cut containing t, or null. */
export function cutAt(cuts: [number, number][], t: number): [number, number] | null {
  const k = findAt(cuts, t, (x) => x[0]);
  return k >= 0 && t < cuts[k][1] ? cuts[k] : null;
}

/** The filler words that no cut covers yet. */
export function fillersLeft(st: State, cuts: [number, number][]): number {
  return st.words.filter((w) => w.filler && cutAt(cuts, w.s + 0.01) === null).length;
}

/** Master time to output time (cuts removed). */
export function toOutput(cuts: [number, number][], t: number): number {
  let removed = 0;
  for (const [s, e] of cuts) {
    if (e <= t) removed += e - s;
    else if (s < t) removed += t - s;
    else break;
  }
  return t - removed;
}

/** Output time (cuts removed) to master time. */
export function toMaster(cuts: [number, number][], out: number): number {
  let t = out;
  for (const [s, e] of cuts) {
    if (s <= t + 1e-9) t += e - s;
    else break;
  }
  return t;
}

/** What the person typed in the find field. A text in the shape of a time ("1:05", "64") is a time. Each other text
 *  is a phrase to find in the script. */
export type FindQuery = { kind: "time"; t: number } | { kind: "phrase"; text: string };
export function findQuery(text: string): FindQuery {
  const t = parseClock(text);
  return typeof t === "number" ? { kind: "time", t } : { kind: "phrase", text };
}

/** The places where a phrase is said: each run of words that matches the words of the query in order, without regard
 *  to case or punctuation. The last word of the query can be the start of a word, so a hit shows while the person
 *  types. A query with no letter and no digit matches no word. */
export function findPhrase(words: Word[], query: string): { from: number; to: number }[] {
  const bare = (s: string) => s.toLowerCase().replace(/[^\p{L}\p{N}']/gu, "");
  const want = query.split(/\s+/).map(bare).filter((t) => t !== "");
  const said = words.map((w) => bare(w.text));
  const last = want.length - 1;
  const out: { from: number; to: number }[] = [];
  for (let k = 0; want.length > 0 && k + want.length <= said.length; k++) {
    if (want.every((t, j) => (j < last ? said[k + j] === t : said[k + j].startsWith(t)))) out.push({ from: k, to: k + last });
  }
  return out;
}

/** Parse "17:04", "1:02:03", "64" or "17:04.5" into seconds; null when it is not a time. */
export function parseClock(text: string): number | null {
  const m = text.trim().match(/^(?:(\d+):)?(\d{1,2}):(\d{1,2}(?:\.\d+)?)$|^(\d+(?:\.\d+)?)$/);
  if (!m) return null;
  if (m[4] !== undefined) return parseFloat(m[4]);
  return (m[1] ? parseInt(m[1]) * 3600 : 0) + parseInt(m[2]) * 60 + parseFloat(m[3]);
}

/** Each transcript speaker id goes to the person whose camera is on screen most while they talk. */
export function speakerPeople(st: State, shots: Shot[]): Map<number, Camera> {
  const votes = new Map<number, Map<string, number>>();
  for (const w of st.words) {
    const cam = cameraAt(shots, (w.s + w.e) / 2);
    const m = votes.get(w.spk) ?? new Map();
    m.set(cam, (m.get(cam) ?? 0) + (w.e - w.s));
    votes.set(w.spk, m);
  }
  const out = new Map<number, Camera>();
  for (const [spk, m] of votes) {
    const best = [...m.entries()].sort((a, b) => b[1] - a[1])[0]?.[0];
    const cam = st.cameras.find((c) => c.id === best);
    if (cam) out.set(spk, cam);
  }
  return out;
}

export function clock(t: number, tenths = false): string {
  const neg = t < 0; t = Math.abs(t);
  const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
  const ss = tenths ? s.toFixed(1).padStart(4, "0") : String(Math.floor(s)).padStart(2, "0");
  return (neg ? "−" : "") + (h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`);
}

const VOICE_COLORS = ["#7161e0", "#0f7e5c", "#c04873", "#945d00", "#2a78d6", "#6d6b67"];

/** Who each transcript speaker is. With several cameras, the person whose camera shows them most; with one camera,
 * the project's speaker names ("Speaker 1" until renamed). */
export function voices(st: State, shots: Shot[]): Map<number, Voice> {
  const out = new Map<number, Voice>();
  if (st.cameras.length > 1) {
    for (const [spk, cam] of speakerPeople(st, shots)) out.set(spk, { name: cam.person, color: cam.color, key: String(spk) });
    return out;
  }
  const ids = [...new Set(st.words.map((w) => w.spk))].sort((a, b) => a - b);
  ids.forEach((spk, k) => {
    const names = got(st.speakers);
    const named = names ? names[String(spk)] : undefined;
    out.set(spk, { name: named === undefined ? `Speaker ${k + 1}` : named, color: VOICE_COLORS[k % VOICE_COLORS.length], key: String(spk) });
  });
  return out;
}
