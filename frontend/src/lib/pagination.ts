import type { PaginatedResponse } from "@/types/api";

export const PAGE_SIZES = [10, 20, 30, 50, 100];
export const DEFAULT_PAGE_SIZE = PAGE_SIZES[0];
export const DEFAULT_GRID_PAGE_SIZE = PAGE_SIZES[1];

export function pageCount(total: number, size: number) {
  return Math.max(1, Math.ceil(total / size));
}

// Both video pickers use an upstream API that accepts at most 50 rows per request.
export async function videoLibraryPage<T>(
  page: number, size: number,
  load: (pageNum: number, pageSize: number) => Promise<PaginatedResponse<T>>,
): Promise<PaginatedResponse<T>> {
  if (size <= 50) return load(page, size);
  const firstPage = (page - 1) * 2 + 1;
  const first = await load(firstPage, 50);
  if (first.total <= firstPage * 50) return { items: first.items, total: first.total };
  const second = await load(firstPage + 1, 50);
  return { items: [...first.items, ...second.items], total: second.total };
}
