export const quoteLabels = {
  codigo_cotizacion: "Código de cotización",
  asesor: "Asesor",
  sede: "Sede",
  monto_cotizacion: "Monto de cotización",
} as const;

export type QuoteField = keyof typeof quoteLabels;
export type QuoteRow = Record<QuoteField | "telefono", string>;

export async function readQuotes(file: File): Promise<QuoteRow[]> {
  const XLSX = await import("xlsx");
  const book = XLSX.read(await file.arrayBuffer(), { type: "array", sheetRows: 5002 });
  const sheet = book.Sheets[book.SheetNames[0]];
  const rows = XLSX.utils.sheet_to_json<string[]>(sheet, { header: 1, raw: false, defval: "", blankrows: false });
  const headers = (rows.shift() ?? []).map((cell) => String(cell).trim().toLowerCase()
    .normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/\s+/g, "_"));
  if (!headers.includes("telefono")) throw new Error("Falta la columna telefono en la primera hoja.");
  if (new Set(headers.filter(Boolean)).size !== headers.filter(Boolean).length)
    throw new Error("El Excel tiene encabezados repetidos.");
  if (!rows.length || rows.length > 5000 || sheet["!fullref"] && XLSX.utils.decode_range(sheet["!fullref"]).e.r > 5000)
    throw new Error("El Excel debe contener entre 1 y 5000 filas de datos.");
  return rows.map((row, index) => {
    const value = (key: string) => String(row[headers.indexOf(key)] ?? "").trim();
    const telefono = value("telefono");
    if (!/^\+?[\d ()-]+$/.test(telefono) || !/^\d{8,15}$/.test(telefono.replace(/\D/g, "")))
      throw new Error(`Revisa el teléfono en la fila ${index + 2}.`);
    return { telefono, codigo_cotizacion: value("codigo_cotizacion"), asesor: value("asesor"),
      sede: value("sede"), monto_cotizacion: value("monto_cotizacion") };
  });
}
