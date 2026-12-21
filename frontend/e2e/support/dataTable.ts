// The shape a Gherkin Data Table may have in this harness (#1691, closing the
// table contract #1688 left to #1692).
//
// A table is a structured step argument, so its columns are part of the step
// contract: the CONSUMING step validates it and fails with the offending row,
// the same rule as for a malformed `{seed.*}` reference. A step which ignores
// the shape turns a typo in a feature file into a misleading assertion, which
// #1688 calls a harness bug.

/** The header a field/value table is written with. */
export const FIELD_TABLE_COLUMNS = ["field", "value"] as const;

/**
 * Reads a `field | value` table into pairs.
 *
 * Only one table with the expected header is accepted: a renamed column would
 * silently produce `undefined` field names, and a second table below the step
 * would not say which assertion its rows belong to. The header is answered as a
 * whole rather than looked up cell by cell: a column named twice or a third
 * column beside the two is a table whose extra cells no pair reads, and reading
 * it by the first index of each name would drop them without a word (#1691
 * review).
 */
export function fieldTableRows(table: { raw: () => string[][] }): [field: string, value: string][] {
  const rows = table.raw();
  if (rows.length < 2) {
    throw new Error(
      `a field table needs the header row '${FIELD_TABLE_COLUMNS.join(" | ")}' and at least one row below it, got ${rows.length} row(s)`,
    );
  }
  const [header, ...values] = rows;
  const columns = header.map((cell) => cell.trim().toLowerCase());
  // The header as a whole: same number of columns and each name once — a name
  // given twice has displaced the other, so it fails this check rather than
  // being read by its first index.
  const isTheHeader =
    columns.length === FIELD_TABLE_COLUMNS.length &&
    FIELD_TABLE_COLUMNS.every((name) => columns.includes(name));
  if (!isTheHeader) {
    throw new Error(
      `a field table needs the columns '${FIELD_TABLE_COLUMNS.join(" | ")}', got '${header.join(" | ")}'`,
    );
  }
  const field = columns.indexOf("field");
  const value = columns.indexOf("value");
  return values.map((row) => {
    const pair: [string, string] = [row[field]?.trim() ?? "", row[value]?.trim() ?? ""];
    if (!pair[0]) throw new Error(`a field table row needs a field name, got '${row.join(" | ")}'`);
    if (!pair[1]) throw new Error(`the field table row for "${pair[0]}" has no value`);
    return pair;
  });
}
