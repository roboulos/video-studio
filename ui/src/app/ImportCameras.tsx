// The question of a drop of 2 to 4 videos: one talk filmed on N cameras (one project, import_cameras), or N videos
// (one project each, import_video). For one talk the person names who sits in front of each camera.
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"

/** The count of files that one talk takes: 2 to 4 cameras (the server's import_cameras refuses others). */
export function isCameraCount(n: number): boolean {
  return n >= 2 && n <= 4
}

export function ImportCamerasDialog({ files, onTalk, onVideos, onCancel }: {
  files: File[]
  /** One talk: people[i] is the person on the camera of files[i]. */
  onTalk: (people: string[]) => void
  onVideos: () => void
  onCancel: () => void
}) {
  const n = files.length
  const [people, setPeople] = useState<string[]>(() => files.map((_f, i) => "Camera " + (i + 1)))
  const ready = people.every((p) => p.trim() !== "")
  return (
    <Dialog open onOpenChange={(open) => { if (!open) onCancel() }}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>One talk on {n} cameras, or {n} videos?</DialogTitle>
          <DialogDescription>One talk becomes one video: synced by the sound, one mix, and the picture on whoever talks. Name the person in front of each camera.</DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-3">
          {files.map((f, i) => (
            <div key={i} className="flex flex-col gap-1.5">
              <Label htmlFor={"camera-person-" + i}>Camera {i + 1} · <span className="font-normal text-muted-foreground">{f.name}</span></Label>
              <Input id={"camera-person-" + i} value={people[i]} onChange={(e) => setPeople(people.map((p, k) => (k === i ? e.target.value : p)))} />
            </div>
          ))}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onVideos}>{n} videos</Button>
          <Button disabled={!ready} onClick={() => onTalk(people.map((p) => p.trim()))}>One talk</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
