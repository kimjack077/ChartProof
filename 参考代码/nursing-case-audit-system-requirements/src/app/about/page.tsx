import { count } from "drizzle-orm";
import { db } from "@/db";
import { dictionary, docTemplate, rule, staff } from "@/db/schema";
import { getLlm } from "@/lib/core";

export const dynamic = "force-dynamic";

export default async function About() {
  const [[d], [s], [r], [t]] = await Promise.all([db.select({ n: count() }).from(dictionary), db.select({ n: count() }).from(staff), db.select({ n: count() }).from(rule), db.select({ n: count() }).from(docTemplate)]);
  const llm = await getLlm();
  const rows: [string, string][] = [
    ["软件版本", "ChartProof 1.0（需求基线：详细版 V7，2026-12-19 修订）"],
    ["运行形态", "本机运行的 Web 应用（Next.js + PostgreSQL），默认离线、数据不出本机"],
    ["OCR 模型", "本构建未内置离线 OCR 模型：文本型 PDF 直接提取文本层；图片/照片页可手工录入文字，或经可选的多模态辅助识别"],
    ["当前模式", llm.enabled ? "大模型辅助已开启" : "离线模式（不发起任何网络请求）"],
    ["词典", `${d.n} 条（预置，待科室确认）`], ["人员名册", `${s.n} 人`], ["规则", `${r.n} 条（均带版本号）`], ["文书模板", `${t.n} 个`],
    ["数据库结构版本", "1"], ["联网更新", "不提供"],
  ];
  return (
    <div className="max-w-4xl space-y-4">
      <h1 className="text-xl font-semibold">关于 / 使用说明</h1>
      <div className="card"><table className="tbl"><tbody>{rows.map(([k, v]) => <tr key={k}><td className="w-36 font-medium">{k}</td><td>{v}</td></tr>)}</tbody></table></div>
      <div className="card text-sm leading-relaxed">
        <h3 className="mb-2 font-semibold">使用流程（打开即用，不需要登录）</h3>
        <ol className="list-decimal space-y-1 pl-5">
          <li><b>HIS 导出</b>：在电子病历客户端中选择文书，通过“打印 → Microsoft Print to PDF”导出（命名建议“住院号姓名文书类型_日期”，仅作辅助）。</li>
          <li><b>导入与归组</b>：在“患者组”页拖拽或选择文件/文件夹导入；同一患者的多份 PDF/照片归入同一患者组；同一文书的多张照片勾选“合并”，并可调整页序。</li>
          <li><b>病例概况</b>：在患者组内填写分娩方式、是否无痛、是否下病重、有无手术等（可稍后补充，也可由系统根据文书给出建议后确认）。概况决定应有文书和时点/频次类规则是否适用。</li>
          <li><b>开始校对</b>：点击“开始校对”，系统执行单文书、跨文书、应有文书、医嘱频次规则，生成问题清单、复核清单和人工检查清单。</li>
          <li><b>查看与定位</b>：点击“定位原文”跳到原页并高亮；可校正识别文字或字段值后自动重跑规则（保留修正人和时间）。</li>
          <li><b>打印</b>：“打印清单”可选清单类型、是否显示姓名/住院号/床号、A4 横/纵向；打印预览后调用系统打印或“另存为 PDF”留档。</li>
          <li><b>回 HIS 修改并标记</b>：对照清单回 HIS 修改，然后在系统中标记问题“已处理/无需处理”，文书“已在 HIS 修改”。系统不做退回重改和重复上传复查的循环。</li>
        </ol>
        <h3 className="mb-2 mt-4 font-semibold">审核结论含义</h3>
        <ul className="list-disc space-y-1 pl-5">
          <li><b>不合格</b>：至少一条已启用的 L1 规则在字段可信、前提完整时命中。</li>
          <li><b>待人工复核</b>：无 L1 命中，但有未处理的复核项（低置信、应有文书待确认、L2 提示、AI 提示、缺少模板等）。</li>
          <li><b>无法校对</b>：文件损坏、没有可用文字、文书类型未知等，已说明原因。</li>
          <li><b>未发现已配置规则问题</b>：本次已配置规则未发现问题，<b>不等同于绝对合格</b>。</li>
        </ul>
        <h3 className="mb-2 mt-4 font-semibold">重要说明</h3>
        <ul className="list-disc space-y-1 pl-5">
          <li>所有阈值、时点、药物用法均采用历年汇总中的默认说法，标注“待科室确认”，确认前仅供试用提示，不作为正式考核依据。</li>
          <li>本系统只检查“写得全不全、前后是否一致、写法是否符合科室约定”，不替代 HIS，不做诊断/治疗/用药建议，不改变原始病历的法律效力。</li>
          <li>原始 PDF 和照片永不修改，只读保留；识别结果、工作副本均为副本。</li>
          <li>勾选框、签名图样、体温曲线的图像判读属于 L2/L3：不可靠时转复核或人工检查清单。</li>
        </ul>
      </div>
    </div>
  );
}
