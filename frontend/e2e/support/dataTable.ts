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
 * would not say which assertion its rows belong to.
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
  const field = columns.indexOf("field");
  const value = columns.indexOf("value");
  if (field < 0 || value < 0) {
    throw new Error(
      `a field table needs the columns '${FIELD_TABLE_COLUMNS.join(" | ")}', got '${header.join(" | ")}'`,
    );
  }
  return values.map((row) => {
    const pair: [string, string] = [row[field]?.trim() ?? "", row[value]?.trim() ?? ""];
    if (!pair[0]) throw new Error(`a field table row needs a field name, got '${row.join(" | ")}'`);
    if (!pair[1]) throw new Error(`the field table row for "${pair[0]}" has no value`);
    return pair;
  });
}
