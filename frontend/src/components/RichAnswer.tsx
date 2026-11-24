import React from 'react';

/**
 * Runs of Latin letters, digits and their joiners ("A05_large_rows - Transactions", "12000", "CUST-001")
 * are wrapped in their own left-to-right isolate. Without it the browser reorders them against the
 * surrounding Arabic punctuation and the sentence reads scrambled.
 */
const LTR_RUN = /[A-Za-z0-9_]+(?:[ \-./:@]+[A-Za-z0-9_]+)*/g;

export function isolateLtr(text: string, keyBase = 0): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  let last = 0;
  let m: RegExpExecArray | null;
  const re = new RegExp(LTR_RUN.source, 'g');
  let key = keyBase;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) out.push(text.slice(last, m.index));
    out.push(
      <bdi key={`l${key++}`} dir="ltr">
        {m[0]}
      </bdi>,
    );
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

/** Inline: **bold** and [Source N ...] citation tags (shown as a small numbered chip). */
function inline(text: string): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  const re = /\*\*(.+?)\*\*|\[(?:Source|المصدر)\s*\[?(\d+)\]?[^\]]*\]/gi;
  let last = 0;
  let m: RegExpExecArray | null;
  let key = 0;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) out.push(...isolateLtr(text.slice(last, m.index), key * 100));
    if (m[1] !== undefined) {
      out.push(<strong key={key++}>{isolateLtr(m[1], key * 100)}</strong>);
    } else {
      out.push(
        <sup
          key={key++}
          dir="ltr"
          className="mx-0.5 px-1 rounded bg-blue-50 text-blue-700 text-[10px] font-semibold"
        >
          {m[2]}
        </sup>,
      );
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(...isolateLtr(text.slice(last), (key + 1) * 100));
  return out;
}

type Block =
  | { kind: 'heading'; level: number; text: string }
  | { kind: 'list'; items: string[] }
  | { kind: 'para'; text: string };

function parse(text: string): Block[] {
  const blocks: Block[] = [];
  let list: string[] | null = null;
  let para: string[] = [];
  const flushPara = () => {
    if (para.length) blocks.push({ kind: 'para', text: para.join(' ') });
    para = [];
  };
  const flushList = () => {
    if (list) blocks.push({ kind: 'list', items: list });
    list = null;
  };
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    const bullet = /^(?:[-*•]|\d+[.)])\s+(.*)$/.exec(line);
    if (!line) {
      flushPara();
      flushList();
    } else if (heading) {
      flushPara();
      flushList();
      blocks.push({ kind: 'heading', level: heading[1].length, text: heading[2] });
    } else if (bullet) {
      flushPara();
      (list ??= []).push(bullet[1]);
    } else {
      flushList();
      para.push(line);
    }
  }
  flushPara();
  flushList();
  return blocks;
}

/**
 * Readable answer text. Each block picks its own direction (dir="auto") so Arabic reads right-to-left
 * and English left-to-right inside the same answer, instead of one direction scrambling the other.
 */
export default function RichAnswer({ text }: { text: string }) {
  return (
    <div className="space-y-3 text-sm leading-7 text-gray-800">
      {parse(text).map((b, i) => {
        if (b.kind === 'heading') {
          return (
            <h3 key={i} dir="auto" className="pt-2 font-bold text-gray-900 border-b border-gray-200 pb-1 text-start">
              {inline(b.text)}
            </h3>
          );
        }
        if (b.kind === 'list') {
          return (
            <ul key={i} dir="auto" className="list-disc ps-6 space-y-1 text-start">
              {b.items.map((it, j) => (
                <li key={j} dir="auto">
                  {inline(it)}
                </li>
              ))}
            </ul>
          );
        }
        return (
          <p key={i} dir="auto" className="text-start">
            {inline(b.text)}
          </p>
        );
      })}
    </div>
  );
}
