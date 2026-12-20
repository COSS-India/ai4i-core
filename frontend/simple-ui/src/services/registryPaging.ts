/**
 * Registry lists (`GET /tools`, `/agents`, `/skills`, `/tool-versions`) are
 * cursor-paged by name. List views load every page up to MAX_ROWS and then
 * search and page in the browser, as the tables do for other admin lists.
 */

export const PAGE_LIMIT = 200;
/** Rows a list view loads at most. */
const MAX_ROWS = 5000;

interface RegistryPage<T> {
  items: T[];
  next_cursor: string | null;
}

export async function fetchAllPages<T>(
  fetchPage: (cursor: string | null) => Promise<RegistryPage<T>>,
): Promise<T[]> {
  const items: T[] = [];
  let cursor: string | null = null;
  do {
    const page: RegistryPage<T> = await fetchPage(cursor);
    items.push(...page.items);
    cursor = page.next_cursor;
  } while (cursor !== null && items.length < MAX_ROWS);
  return items;
}
