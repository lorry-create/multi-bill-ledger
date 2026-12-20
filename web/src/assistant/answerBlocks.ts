/** A tiny passive block formatter. All content is bound as Vue text, not HTML. */
type AnswerBlock =
  | { kind: "paragraph" | "heading" | "code"; text: string; level?: number; language?: string }
  | { kind: "bullet" | "numbered"; items: string[]; start?: number };

export function answerBlocks(value: string): AnswerBlock[] {
  const blocks: AnswerBlock[] = [];
  const lines = value.replace(/\r\n?/g, "\n").split("\n");
  let paragraph: string[] = [];
  function flush() {
    if (!paragraph.length) return;
    blocks.push({ kind: "paragraph", text: paragraph.join("\n") });
    paragraph = [];
  }
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]!;
    const fence = /^ {0,3}(`{3,}|~{3,})([\w.+#-]{0,20})\s*$/.exec(line);
    if (fence) {
      flush();
      const marker = fence[1]!;
      const end = new RegExp("^ {0,3}" + marker[0] + "{" + marker.length + ",}\\s*$");
      const contents: string[] = [];
      while (i + 1 < lines.length) {
        const next = lines[++i]!;
        if (end.test(next)) break;
        contents.push(next);
      }
      blocks.push({ kind: "code", text: contents.join("\n"), language: fence[2] || undefined });
      continue;
    }
    const heading = /^ {0,3}(#{1,4})\s+(.+)$/.exec(line);
    if (heading) {
      flush();
      blocks.push({ kind: "heading", text: heading[2]!, level: heading[1]!.length });
      continue;
    }
    const bullet = /^ {0,3}[-+*]\s+(.+)$/.exec(line);
    const numbered = /^ {0,3}(\d{1,3})[.)]\s+(.+)$/.exec(line);
    if (bullet || numbered) {
      flush();
      const group = numbered ? "numbered" : "bullet";
      const last = blocks.at(-1);
      if (i > 0 && lines[i - 1]!.trim() && last?.kind === group) {
        last.items.push(numbered ? numbered[2]! : bullet![1]!);
      } else {
        blocks.push({ kind: group, items: [numbered ? numbered[2]! : bullet![1]!],
          start: numbered ? Number(numbered[1]) : undefined });
      }
      continue;
    }
    if (!line.trim()) flush();
    else paragraph.push(line);
  }
  flush();
  return blocks;
}
