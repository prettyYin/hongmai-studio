import type { Position } from "./clipRemix";
import type { Pins } from "./clipStudio";

export interface PinEdit {
  key?: string;
  remove: boolean;
}

// Keep child locks independent so releasing a group restores the previous child locks.
export function previewPins(saved: Pins["pins"], edits: PinEdit[]) {
  const keys = new Set(saved.map(pin => pin.key));
  for (const { key, remove } of edits) {
    if (!key) keys.clear();
    else if (remove) keys.delete(key);
    else keys.add(key);
  }
  return keys;
}

// The server may split or join timeline positions when it replans. Until then,
// mark the visible positions touched by each group, shot or donor subshot.
export function previewFrames(positions: Position[], keys: Set<string>) {
  const ranges = Array.from(keys, key => key.split("/")[0].split("-").map(Number));
  return positions.filter(row => ranges.some(([start, end]) =>
    start < row.end_frame && end > row.start_frame)).map(row => row.start_frame);
}
