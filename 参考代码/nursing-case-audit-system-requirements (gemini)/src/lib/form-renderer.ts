export interface RenderedBlockSpec {
  text: string;
  confidence: number;
  bbox: [number, number, number, number]; // [x1, y1, x2, y2] 0..1
  source: "text_pdf" | "ocr" | "ai" | "manual";
  fieldCode?: string;
}

export interface FormRenderInput {
  docTypeName: string;
  title: string;
  patientName: string;
  inpatientNo: string;
  bedNo: string;
  admissionDate: string;
  pageIndex: number;
  lines: {
    label: string;
    value: string;
    confidence?: number;
    fieldCode?: string;
    highlight?: boolean;
  }[];
  hasCurve?: boolean;
  hasSignatureBox?: boolean;
  signaturePresent?: boolean;
  isTextPdf?: boolean;
}

function escapeXml(str: string): string {
  return str
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;");
}

export function generateNursingFormPage(input: FormRenderInput): {
  imageDataUrl: string;
  blocks: RenderedBlockSpec[];
  rawText: string;
} {
  const W = 1000;
  const H = 1414;
  const source: "text_pdf" | "ocr" = input.isTextPdf ? "text_pdf" : "ocr";

  const blocks: RenderedBlockSpec[] = [];
  const textParts: string[] = [];

  // Header title
  const headerTitle = `产科护理文书（HIS 打印件） - ${input.docTypeName}`;
  blocks.push({
    text: headerTitle,
    confidence: 0.99,
    bbox: [0.18, 0.04, 0.82, 0.08],
    source,
    fieldCode: "doc_header",
  });
  textParts.push(headerTitle);

  // Patient metadata row
  const metaText = `姓名：${input.patientName}   住院号：${input.inpatientNo}   床号：${input.bedNo}   入院日期：${input.admissionDate}   第${input.pageIndex}页`;
  blocks.push({
    text: `姓名：${input.patientName}`,
    confidence: 0.98,
    bbox: [0.06, 0.095, 0.24, 0.125],
    source,
    fieldCode: "patient_name",
  });
  blocks.push({
    text: `住院号：${input.inpatientNo}`,
    confidence: 0.98,
    bbox: [0.25, 0.095, 0.48, 0.125],
    source,
    fieldCode: "inpatient_no",
  });
  blocks.push({
    text: `床号：${input.bedNo}`,
    confidence: 0.97,
    bbox: [0.49, 0.095, 0.65, 0.125],
    source,
    fieldCode: "bed_no",
  });
  blocks.push({
    text: `入院日期：${input.admissionDate}`,
    confidence: 0.97,
    bbox: [0.66, 0.095, 0.94, 0.125],
    source,
    fieldCode: "admission_date",
  });
  textParts.push(metaText);

  // Body lines inside table
  const startY = 0.16;
  const rowH = 0.055;
  const svgRows: string[] = [];

  input.lines.forEach((line, idx) => {
    const y1 = startY + idx * rowH;
    const y2 = y1 + rowH - 0.008;
    const conf = line.confidence ?? 0.96;

    // Label block
    blocks.push({
      text: line.label,
      confidence: 0.99,
      bbox: [0.06, Number(y1.toFixed(4)), 0.30, Number(y2.toFixed(4))],
      source,
    });

    // Value block
    const valueText = line.value;
    blocks.push({
      text: valueText,
      confidence: conf,
      bbox: [0.31, Number(y1.toFixed(4)), 0.94, Number(y2.toFixed(4))],
      source,
      fieldCode: line.fieldCode,
    });
    textParts.push(`${line.label}：${valueText}`);

    const pxY = Math.round(y1 * H);
    const pxH = Math.round((rowH - 0.004) * H);
    const fillBg = idx % 2 === 0 ? "#ffffff" : "#f8fafc";
    const textColor = conf < 0.85 ? "#b45309" : "#0f172a";

    svgRows.push(`
      <rect x="60" y="${pxY}" width="880" height="${pxH}" fill="${fillBg}" stroke="#cbd5e1" stroke-width="1"/>
      <line x1="305" y1="${pxY}" x2="305" y2="${pxY + pxH}" stroke="#cbd5e1" stroke-width="1"/>
      <text x="74" y="${pxY + 42}" font-family="'Microsoft YaHei', 'PingFang SC', sans-serif" font-size="20" font-weight="600" fill="#334155">${escapeXml(line.label)}</text>
      <text x="322" y="${pxY + 42}" font-family="'Microsoft YaHei', 'PingFang SC', sans-serif" font-size="20" fill="${textColor}">${escapeXml(valueText || "（空）")}</text>
    `);
  });

  // Optional temperature/pulse curve area
  let curveSvg = "";
  if (input.hasCurve) {
    const curveTop = Math.round((startY + input.lines.length * rowH + 0.02) * H);
    const curveH = 230;
    curveSvg = `
      <rect x="60" y="${curveTop}" width="880" height="${curveH}" fill="#fffbeb" stroke="#94a3b8" stroke-width="1.5"/>
      <text x="76" y="${curveTop + 30}" font-family="'Microsoft YaHei', sans-serif" font-size="18" font-weight="600" fill="#475569">体温 / 脉搏曲线网格区（T/P 曲线打点）</text>
      <line x1="60" y1="${curveTop + 70}" x2="940" y2="${curveTop + 70}" stroke="#e2e8f0" stroke-width="1"/>
      <line x1="60" y1="${curveTop + 120}" x2="940" y2="${curveTop + 120}" stroke="#fca5a5" stroke-width="1.5" stroke-dasharray="6,4"/>
      <line x1="60" y1="${curveTop + 170}" x2="940" y2="${curveTop + 170}" stroke="#e2e8f0" stroke-width="1"/>
      <polyline points="120,${curveTop + 135} 260,${curveTop + 120} 400,${curveTop + 95} 540,${curveTop + 115} 680,${curveTop + 130} 820,${curveTop + 125}" fill="none" stroke="#dc2626" stroke-width="3"/>
      <circle cx="120" cy="${curveTop + 135}" r="6" fill="#dc2626"/>
      <circle cx="260" cy="${curveTop + 120}" r="6" fill="#dc2626"/>
      <circle cx="400" cy="${curveTop + 95}" r="6" fill="#dc2626"/>
      <circle cx="540" cy="${curveTop + 115}" r="6" fill="#dc2626"/>
      <circle cx="680" cy="${curveTop + 130}" r="6" fill="#dc2626"/>
      <circle cx="820" cy="${curveTop + 125}" r="6" fill="#dc2626"/>
      <polyline points="120,${curveTop + 160} 260,${curveTop + 150} 400,${curveTop + 140} 540,${curveTop + 155} 680,${curveTop + 162} 820,${curveTop + 158}" fill="none" stroke="#2563eb" stroke-width="2.5"/>
    `;
    const cY1 = Number(((curveTop) / H).toFixed(4));
    const cY2 = Number(((curveTop + curveH) / H).toFixed(4));
    blocks.push({
      text: "体温曲线读数(L2参考): 36.8℃ → 37.0℃ → 37.6℃ → 37.1℃ → 36.9℃",
      confidence: 0.78,
      bbox: [0.06, cY1, 0.94, cY2],
      source,
      fieldCode: "temperature_curve",
    });
    textParts.push("体温曲线读数: 36.8℃, 37.0℃, 37.6℃, 37.1℃, 36.9℃");
  }

  // Optional signature box
  let sigSvg = "";
  if (input.hasSignatureBox) {
    const sigY = H - 170;
    const sigVal = input.signaturePresent ? "已签名（张护师 / 工号1024）" : "";
    sigSvg = `
      <rect x="60" y="${sigY}" width="880" height="90" fill="#f8fafc" stroke="#64748b" stroke-width="1.5"/>
      <text x="80" y="${sigY + 38}" font-family="'Microsoft YaHei', sans-serif" font-size="18" font-weight="600" fill="#334155">签名与核对区域：</text>
      <text x="270" y="${sigY + 52}" font-family="'Microsoft YaHei', sans-serif" font-size="22" fill="${input.signaturePresent ? "#0f766e" : "#dc2626"}">${escapeXml(sigVal || "【签名区域为空】")}</text>
    `;
    blocks.push({
      text: sigVal || "签名区域为空",
      confidence: input.signaturePresent ? 0.91 : 0.72,
      bbox: [0.06, Number((sigY / H).toFixed(4)), 0.94, Number(((sigY + 90) / H).toFixed(4))],
      source,
      fieldCode: "signature_region",
    });
    textParts.push(`签名区域：${sigVal || "空"}`);
  }

  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">
    <rect width="${W}" height="${H}" fill="#ffffff"/>
    <rect x="35" y="30" width="${W - 70}" height="${H - 60}" fill="#ffffff" stroke="#334155" stroke-width="2"/>
    <text x="500" y="88" text-anchor="middle" font-family="'Microsoft YaHei', 'PingFang SC', sans-serif" font-size="28" font-weight="700" fill="#0f172a">${escapeXml(headerTitle)}</text>
    <line x1="60" y1="115" x2="940" y2="115" stroke="#0f172a" stroke-width="2"/>
    <text x="65" y="160" font-family="'Microsoft YaHei', sans-serif" font-size="19" fill="#1e293b">姓名：${escapeXml(input.patientName)}</text>
    <text x="255" y="160" font-family="'Microsoft YaHei', sans-serif" font-size="19" fill="#1e293b">住院号：${escapeXml(input.inpatientNo)}</text>
    <text x="495" y="160" font-family="'Microsoft YaHei', sans-serif" font-size="19" fill="#1e293b">床号：${escapeXml(input.bedNo)}</text>
    <text x="665" y="160" font-family="'Microsoft YaHei', sans-serif" font-size="19" fill="#1e293b">入院：${escapeXml(input.admissionDate)}</text>
    <line x1="60" y1="182" x2="940" y2="182" stroke="#94a3b8" stroke-width="1"/>
    ${svgRows.join("\n")}
    ${curveSvg}
    ${sigSvg}
    <text x="60" y="${H - 42}" font-family="'Microsoft YaHei', sans-serif" font-size="14" fill="#64748b">来源路径：${input.isTextPdf ? "Microsoft Print to PDF（文本层有效）" : "图片/照片本地OCR识别"}  |  第 ${input.pageIndex} 页</text>
  </svg>`;

  const imageDataUrl = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
  return {
    imageDataUrl,
    blocks,
    rawText: textParts.join("\n"),
  };
}
