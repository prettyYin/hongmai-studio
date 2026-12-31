import type { Position, Replacement } from "./clipRemix";
import type { ShotNode } from "./clipStudio";

type ShotMatch = {
  row: Position;
  coverage?: "full" | "partial";
  sources: Replacement[];
};

// Compare the cut list and rendered shots on the original clock.
export function shotReplacements(tree: ShotNode[], positions: Position[]) {
  const matches = new Map<string, ShotMatch>();
  function visit(node: ShotNode, candidates: Position[]) {
    const rows = candidates.filter(row => row.start_ms < node.end_ms - .01 && row.end_ms > node.start_ms + .01);
    if (!rows.length) return;
    const row = rows[0];
    const match: ShotMatch = { row, sources: [] };
    matches.set(node.key, match);
    for (const child of node.children) visit(child, rows);

    // Expanded donor shots are relative to their inserted clip. Only an
    // explicit edit replaces a shot within that clip.
    if (node.slot) {
      const [parent, at] = node.slot.split("/");
      const edit = String(row.start_frame) === parent && row.replacement?.edits?.[at];
      if (edit) {
        match.sources.push(edit);
        match.coverage = "full";
      }
      return;
    }
    const changed = rows.filter(r => r.replacement);
    if (!changed.length) return;
    // A single timeline position may contain a partially edited donor group.
    // Propagate its state even when every position in the outer group is filled.
    const children = node.children.map(child => matches.get(child.key));
    const hasPartialChild = children.some(child => child?.coverage === "partial");
    const editedSlots = node.children.some((child, i) => child.slot && children[i]?.coverage);
    const partialSlots = editedSlots && children.some(child => !child?.coverage);
    const complete = changed.length === rows.length && row.start_ms <= node.start_ms + .01
      && rows.every((r, i) => !i || r.start_ms <= rows[i - 1].end_ms + .01)
      && rows[rows.length - 1].end_ms >= node.end_ms - .01;
    match.coverage = complete && !hasPartialChild && !partialSlots ? "full" : "partial";
    const nested = children.flatMap(child => child?.sources ?? []);
    match.sources = [...new Set(nested.length ? nested : changed.flatMap(r => r.replacement ?? []))];
  }
  for (const node of tree) visit(node, positions);
  return matches;
}
