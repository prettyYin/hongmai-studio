import type { ScriptLine } from "@/lib/clipLab";

export interface TimedLine {
  index: number;
  line: ScriptLine;
  start: number;
  end: number;
}

export function isSpoken(line: ScriptLine) {
  return line.origin !== "screen" && line.is_speech !== false;
}

// Give each spoken cue one owner. Equal overlaps go to the earlier shot.
// Keep its original clock for playback, highlighting and editing.
export function indexScript(lines: ScriptLine[], boundaries: number[]) {
  const shots = boundaries.slice(1).map(() => [] as number[]);

  // PATCH uses the original array index, even when hidden lines come first.
  lines.forEach((line, index) => {
    if (!isSpoken(line)) return;
    const { start_ms: start, end_ms: end } = line;
    let owner = -1, longest = 0;
    for (let i = 0; i < shots.length && boundaries[i] < end; i++) {
      const overlap = Math.min(end, boundaries[i + 1]) - Math.max(start, boundaries[i]);
      if (overlap > longest) {
        longest = overlap;
        owner = i;
      }
    }
    if (owner >= 0) shots[owner].push(index);
  });

  // A folded row is the ordered union of its physical shots, independent of
  // any nested groups. Two different readings of the same words stay distinct.
  return (firstShot: number, lastShot: number): TimedLine[] => {
    const indices = shots.slice(firstShot - 1, lastShot).flat();
    return indices.sort((a, b) => a - b).map((index) => ({
      index, line: lines[index],
      start: lines[index].start_ms,
      end: lines[index].end_ms,
    }));
  };
}
