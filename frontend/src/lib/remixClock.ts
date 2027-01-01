import type { Plan, Position } from "./clipRemix";
import type { Cue, ShotNode } from "./clipStudio";

// Keep the same path object between cuts so playback doesn't redraw the shot list every frame.
export function shotTimeline(tree: ShotNode[]) {
  function level(nodes: ShotNode[], path: string[]): (ms: number) => string[] {
    const spans = nodes.map(node => ({
      start: node.start_ms, end: node.end_ms, find: level(node.children, [...path, node.key]),
    }));
    return ms => {
      const span = spans.find(s => s.start <= ms && ms < s.end);
      return span ? span.find(ms) : path;
    };
  }
  const find = level(tree, []);
  const end = tree.at(-1)?.end_ms ?? 0;
  return (ms: number) => find(Math.max(0, Math.min(ms, end - .001)));
}

export function cueTime(node: ShotNode, cue: Cue) {
  const start = cue.place === "main" ? cue.start_ms : cue.seek_ms;
  return start != null && start >= node.start_ms && start < node.end_ms ? start : node.start_ms;
}

export function cueShot(nodes: ShotNode[], key: string): number | undefined {
  const node = nodes.find(n => n.lines?.includes(key));
  return node?.children.length ? cueShot(node.children, key) : node?.first;
}

// Keep the editor's frame IDs stable. The audio master is the finished movie,
// and each comparison maps through the same original position independently.
export function remixClock(plan?: Plan) {
  let elapsed = 0;
  const spans = (plan?.positions ?? []).map(row => {
    const at = elapsed;
    const duration = (row.replacement?.whole || row.replacement?.custom_audio_mode === "donor")
      ? row.replacement.duration_ms
      : row.end_ms - row.start_ms;
    elapsed += duration;
    return { at, end: elapsed, row, scale: duration / (row.end_ms - row.start_ms) };
  });
  return {
    duration: elapsed,
    output(ms: number) {
      const s = spans.find(s => s.row.end_ms > ms) ?? spans.at(-1);
      return s ? s.at + (ms-s.row.start_ms)*s.scale : ms;
    },
    original(ms: number) {
      const s = spans.find(s => s.end > ms) ?? spans.at(-1);
      return s ? s.row.start_ms + (ms-s.at)/s.scale : ms;
    },
  };
}

// Snap each cut once, relative to the whole movie. Reserve a pixel for the shot
// and one for its divider where space permits, even for a single-frame cut.
export function remixTrack(rows: Position[], master: ReturnType<typeof remixClock>, total: number, width: number) {
  const minimum = Math.min(2, Math.floor(width / Math.max(1, rows.length)));
  let edge = 0;
  const blocks = rows.map((row, i) => {
    const start = edge;
    const from = master.output(row.start_ms);
    const to = master.output(row.end_ms);
    const ideal = total ? to / total * width : 0;
    const limit = width - (rows.length - i - 1) * minimum;
    edge = minimum ? Math.min(limit, Math.max(start + minimum, Math.round(ideal))) : ideal;
    return { row, start, end: edge, from, to };
  });
  return {
    blocks,
    // Interpolate inside the same visible block that receives the click.
    position(ms: number) {
      if (!blocks.length) return total ? ms / total * width : 0;
      const block = blocks.find(b => ms < b.row.end_ms);
      if (!block) return width;
      const fraction = (master.output(ms) - block.from) / (block.to - block.from);
      return block.start + Math.max(0, fraction) * (block.end - block.start);
    },
    timeAt(x: number) {
      if (!width || x <= 0) return 0;
      if (!blocks.length) return x / width * total;
      const block = blocks.find(b => x < b.end);
      if (!block) return blocks[blocks.length - 1].row.end_ms;
      const fraction = (x - block.start) / (block.end - block.start);
      return master.original(block.from + fraction * (block.to - block.from));
    },
  };
}
