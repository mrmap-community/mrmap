/**
 * The formatted XML view of the CSW client (#1540).
 *
 * Display-only: the response's own text is the download and the raw tab, this
 * pretty print never travels back anywhere. It returns `null` when the
 * document is not well-formed, so the viewer can name that honestly instead
 * of showing a silently mangled "formatted" document.
 *
 * The result is rendered as plain text; nothing parsed from the catalogue is
 * ever handed to the DOM as markup.
 */

const INDENT = "  ";

const escapeText = (value: string): string =>
  value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");

const escapeAttribute = (value: string): string =>
  escapeText(value).replaceAll('"', "&quot;");

const serializeElement = (element: Element, depth: number): string => {
  const pad = INDENT.repeat(depth);
  const name = element.tagName;
  const attributes = Array.from(element.attributes)
    .map(
      (attribute) => ` ${attribute.name}="${escapeAttribute(attribute.value)}"`,
    )
    .join("");
  const children = Array.from(element.childNodes);
  const elements = children.filter(
    (node) => node.nodeType === Node.ELEMENT_NODE,
  );
  const text = children
    .filter((node) => node.nodeType === Node.TEXT_NODE)
    .map((node) => node.textContent ?? "")
    .join("")
    .trim();
  if (elements.length === 0 && text === "") {
    return `${pad}<${name}${attributes}/>`;
  }
  if (elements.length === 0) {
    return `${pad}<${name}${attributes}>${escapeText(text)}</${name}>`;
  }
  const body = elements
    .map((child) => serializeElement(child as Element, depth + 1))
    .join("\n");
  return `${pad}<${name}${attributes}>\n${body}\n${pad}</${name}>`;
};

/**
 * Indentated reprint of an XML answer, or `null` when it is not well-formed
 * XML — the caller says so rather than inventing a document to show.
 */
export const formatXml = (text: string): string | null => {
  const trimmed = text.trim();
  if (trimmed === "" || !trimmed.startsWith("<")) {
    return null;
  }
  const document = new DOMParser().parseFromString(trimmed, "application/xml");
  if (
    document.getElementsByTagName("parsererror")[0] ||
    !document.documentElement ||
    document.documentElement.localName === "html"
  ) {
    return null;
  }
  return serializeElement(document.documentElement, 0);
};
