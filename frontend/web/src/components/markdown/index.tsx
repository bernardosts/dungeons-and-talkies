// MarkdownLine: renders one stage line's text as markdown (unit 6). House
// tokens only, minimal classes -- no @tailwindcss/typography. react-markdown
// escapes raw HTML by default (no rehype-raw); rehype-sanitize is
// defense-in-depth against any node that survives remark/hast conversion.
import ReactMarkdown, { type Components } from "react-markdown";
import rehypeSanitize from "rehype-sanitize";
import type { Root, Text } from "hast";

// react-markdown converts `raw` hast nodes (unparsed HTML) to text AFTER all
// rehype plugins run; rehype-sanitize would strip those unknown nodes first.
// Flatten raw -> text up front so raw HTML survives as escaped text (the
// stakeholder ruling) and sanitize remains defense-in-depth for elements.
function flattenRawNodes(node: { children?: unknown[] }): void {
  if (!Array.isArray(node.children)) return;
  node.children = node.children.map((child) => {
    if (
      typeof child === "object" &&
      child !== null &&
      (child as { type?: string }).type === "raw"
    ) {
      const text: Text = { type: "text", value: (child as { value?: string }).value ?? "" };
      return text;
    }
    flattenRawNodes(child as { children?: unknown[] });
    return child;
  });
}

const rawToText = () => (tree: Root) => {
  flattenRawNodes(tree);
};

const headingClass = "font-chrome text-sm font-semibold my-1";

const components: Components = {
  code: ({ children }) => (
    <code className="font-code text-sm bg-parchment-dim/20 px-1 rounded">{children}</code>
  ),
  pre: ({ children }) => (
    <pre className="font-code text-sm border border-parchment-dim p-2 overflow-x-auto my-1">
      {children}
    </pre>
  ),
  ul: ({ children }) => <ul className="list-disc pl-5 my-1">{children}</ul>,
  ol: ({ children }) => <ol className="list-decimal pl-5 my-1">{children}</ol>,
  li: ({ children }) => <li className="leading-snug">{children}</li>,
  blockquote: ({ children }) => (
    <blockquote className="border-l-2 border-parchment-dim pl-2 italic">{children}</blockquote>
  ),
  a: ({ children, href }) => (
    <a href={href} className="underline text-amber-accent">{children}</a>
  ),
  h1: ({ children }) => <h1 className={headingClass}>{children}</h1>,
  h2: ({ children }) => <h2 className={headingClass}>{children}</h2>,
  h3: ({ children }) => <h3 className={headingClass}>{children}</h3>,
  h4: ({ children }) => <h4 className={headingClass}>{children}</h4>,
  h5: ({ children }) => <h5 className={headingClass}>{children}</h5>,
  h6: ({ children }) => <h6 className={headingClass}>{children}</h6>,
};

export function MarkdownLine({ text }: { text: string }) {
  return (
    <ReactMarkdown rehypePlugins={[rawToText, rehypeSanitize]} components={components}>
      {text}
    </ReactMarkdown>
  );
}