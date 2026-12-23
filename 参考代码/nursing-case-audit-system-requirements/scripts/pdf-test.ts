import "dotenv/config";
import { db } from "../src/db";
import { caseGroup, documentPage, ocrBlock } from "../src/db/schema";
import { eq } from "drizzle-orm";
import { importPdf, importImages } from "../src/lib/ingest";
import { nowIso } from "../src/lib/core";

function makePdf(lines: string[]): Buffer {
  let y = 780;
  const content = "BT /F1 12 Tf\n" + lines.map((l) => { const s = `1 0 0 1 50 ${y} Tm (${l}) Tj\n`; y -= 20; return s; }).join("") + "ET";
  const objs = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
    `<< /Length ${content.length} >>\nstream\n${content}\nendstream`,
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
  ];
  let out = "%PDF-1.4\n";
  const offs: number[] = [];
  objs.forEach((o, i) => { offs.push(out.length); out += `${i + 1} 0 obj\n${o}\nendobj\n`; });
  const x = out.length;
  out += `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n` + offs.map((o) => String(o).padStart(10, "0") + " 00000 n \n").join("");
  out += `trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${x}\n%%EOF`;
  return Buffer.from(out, "latin1");
}
(async () => {
  const now = nowIso();
  const [c] = await db.insert(caseGroup).values({ caseCode: "PDF-TEST", createdAt: now, updatedAt: now }).returning();
  const buf = makePdf(["Name ZY20261201 admitted 2026-12-01 08:30", "2026-12-01 09:40 fetal heart 142 bpm", "2026-12-01 10:40 fetal heart 138 bpm", "Blood pressure 120/80 at 11:00"]);
  const r = await importPdf(c.id, "test.pdf", buf);
  console.log(r);
  const pages = await db.select().from(documentPage).where(eq(documentPage.documentId, r.docId!));
  console.log(pages.map((p) => [p.pipeline, p.textLayerStatus, p.diagnosis]));
  const bl = await db.select().from(ocrBlock).where(eq(ocrBlock.documentId, r.docId!));
  console.log(bl.map((b) => [b.text, b.bboxJson]));
  console.log(await importPdf(c.id, "bad.pdf", Buffer.from("not a pdf")));
  const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==", "base64");
  console.log(await importImages(c.id, [{ name: "a.png", buf: png }, { name: "b.heic", buf: png }, { name: "c.bmp", buf: png }], true));
  process.exit(0);
})();
