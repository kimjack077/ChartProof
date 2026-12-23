export interface ProblemTypeSeed {
  seqNo: number;
  docTypeName: string;
  name: string;
  historicalCount: number;
  batchPct: string;
  batchCount: number;
  typicalExamples: string;
  automationTier: "L1" | "L2" | "L3";
  notes: string;
}

export const APPENDIX_A_PROBLEM_TYPES: ProblemTypeSeed[] = [
  { seqNo: 1, docTypeName: "体温单", name: "疼痛评估缺失/未评", historicalCount: 165, batchPct: "31.6%", batchCount: 17, typicalExamples: "手术无疼痛；分娩无疼痛；手术无疼痛评分", automationTier: "L1", notes: "对应 R-TW-03、R-TW-04" },
  { seqNo: 2, docTypeName: "体温单", name: "大便记录缺失或不规范", historicalCount: 123, batchPct: "23.6%", batchCount: 19, typicalExamples: "入院无大便；入院当天无大便；新生儿无大便", automationTier: "L1", notes: "对应 R-TW-02" },
  { seqNo: 3, docTypeName: "体温单", name: "生命体征/血压/TPR漏录", historicalCount: 69, batchPct: "13.2%", batchCount: 16, typicalExamples: "入院无生命体征；分娩无tpr；16号无血压", automationTier: "L1", notes: "对应 R-TW-01" },
  { seqNo: 4, docTypeName: "体温单", name: "体重缺失或错误", historicalCount: 61, batchPct: "11.7%", batchCount: 19, typicalExamples: "分娩无体重；手术无体重；入院无体重", automationTier: "L1", notes: "对应 R-TW-06" },
  { seqNo: 5, docTypeName: "体温单", name: "其他记录问题", historicalCount: 22, batchPct: "4.2%", batchCount: 9, typicalExamples: "产一入院；有误；产三入院", automationTier: "L3", notes: "暂无可执行自动规则，进入人工检查清单" },
  { seqNo: 6, docTypeName: "体温单", name: "转科/转出/出院时间不符", historicalCount: 20, batchPct: "3.8%", batchCount: 9, typicalExamples: "出院时vte未评估；住院待产记录单无转科记录；新生儿转儿科时间错，已改", automationTier: "L1", notes: "对应跨文书转科/出院一致性规则 R-X-02" },
  { seqNo: 7, docTypeName: "体温单", name: "数值或时间记录错误", historicalCount: 18, batchPct: "3.4%", batchCount: 12, typicalExamples: "错误；身高错；记录错误", automationTier: "L2", notes: "对应数值/时间异常提示与 R-ALL-01" },
  { seqNo: 8, docTypeName: "体温单", name: "分娩/手术/清宫未录", historicalCount: 13, batchPct: "2.5%", batchCount: 8, typicalExamples: "未录分娩；无分娩时间；未录手术", automationTier: "L1", notes: "依赖病例概况事件核对" },
  { seqNo: 9, docTypeName: "体温单", name: "出入量记录问题", historicalCount: 10, batchPct: "1.9%", batchCount: 10, typicalExamples: "手术未录出入量；25号错录出入量；4号没有出入量", automationTier: "L2", notes: "出入量表格数值/成对提示" },
  { seqNo: 10, docTypeName: "体温单", name: "勾选/标记漏", historicalCount: 9, batchPct: "1.7%", batchCount: 7, typicalExamples: "12.11血压未勾选，不显示；显示脉搏短绌", automationTier: "L2", notes: "勾选区域图像判读" },
  { seqNo: 11, docTypeName: "体温单", name: "体温未按频次监测", historicalCount: 7, batchPct: "1.3%", batchCount: 4, typicalExamples: "未2h监测体温；体温未2h记录；未按2h测体温", automationTier: "L1", notes: "对应 R-TW-05" },

  { seqNo: 12, docTypeName: "医嘱单", name: "临时医嘱漏签字/未签字", historicalCount: 87, batchPct: "27.4%", batchCount: 15, typicalExamples: "临嘱漏签字；临嘱未签字；临嘱未接", automationTier: "L1", notes: "对应 R-YZ-01" },
  { seqNo: 13, docTypeName: "医嘱单", name: "医嘱未接/未执行", historicalCount: 85, batchPct: "26.7%", batchCount: 16, typicalExamples: "未接医嘱；医嘱未接全；有医嘱未接", automationTier: "L1", notes: "对应 R-YZ-02" },
  { seqNo: 14, docTypeName: "医嘱单", name: "新生儿医嘱未接/未改", historicalCount: 81, batchPct: "25.5%", batchCount: 15, typicalExamples: "新生儿医嘱未接；新生儿临嘱漏签字；新生儿未接", automationTier: "L2", notes: "对应 R-YZ-03（母婴归组待科室确认）" },
  { seqNo: 15, docTypeName: "医嘱单", name: "会诊医嘱未接/未签", historicalCount: 23, batchPct: "7.2%", batchCount: 11, typicalExamples: "麻醉会诊未接；有血培养未接医嘱，会诊未接医嘱", automationTier: "L1", notes: "对应 R-YZ-02 扩展" },
  { seqNo: 16, docTypeName: "医嘱单", name: "与医嘱时间/记录不一致", historicalCount: 18, batchPct: "5.7%", batchCount: 9, typicalExamples: "手术时间不一致；医嘱无持续胎心监护及停止时间；补记医嘱执行时间不对", automationTier: "L1", notes: "跨文书时间一致性" },
  { seqNo: 17, docTypeName: "医嘱单", name: "其他记录问题", historicalCount: 12, batchPct: "3.8%", batchCount: 7, typicalExamples: "有误；合血医嘱？；麻醉拔管医嘱，产后接", automationTier: "L3", notes: "进入人工检查清单" },
  { seqNo: 18, docTypeName: "医嘱单", name: "医嘱下错/未取消(医生侧)", historicalCount: 8, batchPct: "2.5%", batchCount: 4, typicalExamples: "医嘱错，已通知医生；地米未取消（医生）；B超未做，未取消", automationTier: "L3", notes: "涉及临床医生侧医嘱，人工核查" },

  { seqNo: 19, docTypeName: "分娩单", name: "诊断不全或错误", historicalCount: 40, batchPct: "26.5%", batchCount: 15, typicalExamples: "诊断不全；诊断错别字；诊断孕周错", automationTier: "L3", notes: "对应 R-FM-02，可由大模型辅助" },
  { seqNo: 20, docTypeName: "分娩单", name: "卡孕栓用法错误", historicalCount: 36, batchPct: "23.8%", batchCount: 9, typicalExamples: "卡孕栓用法错；卡孕栓用法错误；卡孕栓用法错，已改", automationTier: "L1", notes: "对应 R-FM-01（词典校验）" },
  { seqNo: 21, docTypeName: "分娩单", name: "手术/操作名称错或空项", historicalCount: 16, batchPct: "10.6%", batchCount: 9, typicalExamples: "手术名称；手术名称错误；手术名称和诊断错", automationTier: "L2", notes: "词典核对与手术名称提示" },
  { seqNo: 22, docTypeName: "分娩单", name: "时间不一致", historicalCount: 13, batchPct: "8.6%", batchCount: 10, typicalExamples: "规律记录时间与产程规律时间不符合；破膜时间与入院破膜时间不符合", automationTier: "L1", notes: "对应 R-X-01" },
  { seqNo: 23, docTypeName: "分娩单", name: "产后2h膀胱评估缺失", historicalCount: 10, batchPct: "6.6%", batchCount: 6, typicalExamples: "产后观察2h未记录；未备注膀胱情况；产后观察签名格式错误", automationTier: "L1", notes: "必填项/关键字检查" },
  { seqNo: 24, docTypeName: "分娩单", name: "签名/勾选问题", historicalCount: 9, batchPct: "6.0%", batchCount: 6, typicalExamples: "手术返回交接单未签字；分娩镇痛勾选错误；分娩镇痛？，无医嘱", automationTier: "L2", notes: "勾选与签名区域判读" },
  { seqNo: 25, docTypeName: "分娩单", name: "其他记录问题", historicalCount: 8, batchPct: "5.3%", batchCount: 4, typicalExamples: "未记录清宫情况；徒手剥离胎盘无操作医生", automationTier: "L3", notes: "进入人工检查清单" },
  { seqNo: 26, docTypeName: "分娩单", name: "错别字/备注错误", historicalCount: 7, batchPct: "4.6%", batchCount: 6, typicalExamples: "备注有错别字；纱布压迫止血？；舌下写成设下", automationTier: "L3", notes: "可由大模型语义检查辅助" },
  { seqNo: 27, docTypeName: "分娩单", name: "缩宫素/益母草用法未写", historicalCount: 6, batchPct: "4.0%", batchCount: 5, typicalExamples: "缩宫素未写用法；缩宫素无用法；缩宫素入液静滴途径错", automationTier: "L1", notes: "用药词典与必填核对" },
  { seqNo: 28, docTypeName: "分娩单", name: "与新生儿单/体温单信息不符", historicalCount: 3, batchPct: "2.0%", batchCount: 1, typicalExamples: "胎方位漏记；体温单有大便次数无量；羊水应2度", automationTier: "L1", notes: "跨文书一致性检查" },
  { seqNo: 29, docTypeName: "分娩单", name: "出院评估/交接单未评估", historicalCount: 1, batchPct: "0.7%", batchCount: 1, typicalExamples: "所有出院评估单均未评估", automationTier: "L2", notes: "出院情形触发检查" },

  { seqNo: 30, docTypeName: "产程单", name: "先露位置/检查方式未写", historicalCount: 30, batchPct: "17.8%", batchCount: 8, typicalExamples: "未写先露位置；开全未写先露位置；先露位置未写", automationTier: "L1", notes: "对应 R-CC-01" },
  { seqNo: 31, docTypeName: "产程单", name: "宫颈韧度/硬度记录问题", historicalCount: 27, batchPct: "16.0%", batchCount: 8, typicalExamples: "未写宫颈韧度；开全写宫颈韧度；近全宫颈硬度未记录", automationTier: "L2", notes: "产程阶段规则提示" },
  { seqNo: 32, docTypeName: "产程单", name: "预产期错误", historicalCount: 23, batchPct: "13.6%", batchCount: 12, typicalExamples: "预产期错；预产期填错", automationTier: "L1", notes: "跨文书预产期一致性" },
  { seqNo: 33, docTypeName: "产程单", name: "胎次/胎位/时间等错误", historicalCount: 19, batchPct: "11.2%", batchCount: 10, typicalExamples: "备注输入错误；胎位记录错误；产程单胎次未记录", automationTier: "L2", notes: "跨文书基本字段一致性" },
  { seqNo: 34, docTypeName: "产程单", name: "胎心记录缺失/重复/间隔过长", historicalCount: 17, batchPct: "10.1%", batchCount: 10, typicalExamples: "胎心录入不完整；胎心漏记2小时；少记一次胎心", automationTier: "L1", notes: "对应 R-DC-03 医嘱频次及间隔" },
  { seqNo: 35, docTypeName: "产程单", name: "膀胱/小便评估缺失", historicalCount: 16, batchPct: "9.5%", batchCount: 6, typicalExamples: "未记录膀胱情况；未评估小便；漏记2:30未评估膀胱情况", automationTier: "L2", notes: "每2小时评估小便提示" },
  { seqNo: 36, docTypeName: "产程单", name: "破水/破膜记录错误", historicalCount: 12, batchPct: "7.1%", batchCount: 8, typicalExamples: "未写破没破水；破水描述不准确；产程单记录胎膜未破错误", automationTier: "L1", notes: "对应 R-X-01" },
  { seqNo: 37, docTypeName: "产程单", name: "其他记录问题", historicalCount: 7, batchPct: "4.1%", batchCount: 5, typicalExamples: "产程单空余两小时未记录；23点与待产记录矛盾；漏记23:30", automationTier: "L3", notes: "进入人工检查清单" },
  { seqNo: 38, docTypeName: "产程单", name: "宫缩记录缺失或与催产单不符", historicalCount: 6, batchPct: "3.6%", batchCount: 6, typicalExamples: "17点宫缩与催产单不一致；记录与催产重复；宫缩未写", automationTier: "L2", notes: "跨文书宫缩记录提示" },
  { seqNo: 39, docTypeName: "产程单", name: "无痛记录缺失或重复", historicalCount: 3, batchPct: "1.8%", batchCount: 3, typicalExamples: "无痛未记录；未记录无痛时间；无痛记录两次", automationTier: "L1", notes: "无痛情形下核对" },
  { seqNo: 40, docTypeName: "产程单", name: "转手术室/转产房时间缺失", historicalCount: 3, batchPct: "1.8%", batchCount: 3, typicalExamples: "17:35和18:35都写接手术室？；无转入产房时间；接手术时间和医嘱单时间不一致", automationTier: "L1", notes: "跨文书转入时间核对" },
  { seqNo: 41, docTypeName: "产程单", name: "错别字/附注错误", historicalCount: 2, batchPct: "1.2%", batchCount: 2, typicalExamples: "描述不全；附注描述不清", automationTier: "L3", notes: "可由大模型语义检查辅助" },

  { seqNo: 42, docTypeName: "催产单", name: "预产期错误", historicalCount: 8, batchPct: "20.5%", batchCount: 6, typicalExamples: "预产期错；预产期错误", automationTier: "L1", notes: "跨文书预产期一致性" },
  { seqNo: 43, docTypeName: "催产单", name: "胎次/其他缺项", historicalCount: 6, batchPct: "15.4%", batchCount: 5, typicalExamples: "未写胎次；开全未写先露位置", automationTier: "L2", notes: "缺项核对提示" },
  { seqNo: 44, docTypeName: "催产单", name: "宫缩记录错误或与产程不符", historicalCount: 5, batchPct: "12.8%", batchCount: 5, typicalExamples: "催产宫缩时间多处记录错误；9:10记录错", automationTier: "L2", notes: "跨文书宫缩一致性" },
  { seqNo: 45, docTypeName: "催产单", name: "缩宫素滴数/浓度错误", historicalCount: 4, batchPct: "10.3%", batchCount: 4, typicalExamples: "停滴缩宫素仍写剂量滴数；催产第一行滴数错；浓度未更改", automationTier: "L1", notes: "对应 R-CY-01" },
  { seqNo: 46, docTypeName: "催产单", name: "膀胱/小便评估缺失", historicalCount: 4, batchPct: "10.3%", batchCount: 4, typicalExamples: "18点无小便记录；未评估膀胱；10点后未评估膀胱", automationTier: "L2", notes: "每2小时评估提示" },
  { seqNo: 47, docTypeName: "催产单", name: "破水/破膜写错", historicalCount: 3, batchPct: "7.7%", batchCount: 3, typicalExamples: "破水写未破；破水写成未破；破膜写错", automationTier: "L1", notes: "对应 R-X-01" },
  { seqNo: 48, docTypeName: "催产单", name: "胎心记录缺失", historicalCount: 2, batchPct: "5.1%", batchCount: 2, typicalExamples: "开全先露未写，胎心时间间隔太长；宫口开全至胎儿娩出没有胎心记录", automationTier: "L1", notes: "对应 R-DC-03" },
  { seqNo: 49, docTypeName: "催产单", name: "其他记录问题", historicalCount: 2, batchPct: "5.1%", batchCount: 2, typicalExamples: "其他记录缺漏", automationTier: "L3", notes: "进入人工检查清单" },

  { seqNo: 50, docTypeName: "新生儿单", name: "转科时间/原因/医嘱问题", historicalCount: 18, batchPct: "27.3%", batchCount: 10, typicalExamples: "转出时间错，已改；转科时间与医嘱不一致；有转科时间，无转科医嘱", automationTier: "L1", notes: "新生儿转科情形核对" },
  { seqNo: 51, docTypeName: "新生儿单", name: "5分钟/10分钟评分缺失或错误", historicalCount: 16, batchPct: "24.2%", batchCount: 12, typicalExamples: "5'评分9？已通知已修改；与分娩单描述不一致；新生儿正压通气评分均10分", automationTier: "L1", notes: "对应 R-XSE-01" },
  { seqNo: 52, docTypeName: "新生儿单", name: "签名与医嘱执行人不一致", historicalCount: 12, batchPct: "18.2%", batchCount: 4, typicalExamples: "医嘱执行人与护婴签字不是同一人；护婴与接医嘱不是同一人", automationTier: "L2", notes: "手写/电子签名与名册比对" },
  { seqNo: 53, docTypeName: "新生儿单", name: "孕周/孕产次/畸形信息错误", historicalCount: 9, batchPct: "13.6%", batchCount: 6, typicalExamples: "畸形未体现；复苏方法有？；孕产错", automationTier: "L2", notes: "跨文书基本信息比对" },
  { seqNo: 54, docTypeName: "新生儿单", name: "其他记录问题", historicalCount: 5, batchPct: "7.6%", batchCount: 5, typicalExamples: "大拇指六指表达正确？", automationTier: "L3", notes: "进入人工检查清单" },
  { seqNo: 55, docTypeName: "新生儿单", name: "腕带/脚印/皮肤接触等处置漏项", historicalCount: 2, batchPct: "3.0%", batchCount: 1, typicalExamples: "误勾选肾上腺素；肾上腺素记录错误", automationTier: "L2", notes: "勾选区域与处置核对" },

  { seqNo: 56, docTypeName: "待产单", name: "胎心漏记或间隔超4小时", historicalCount: 43, batchPct: "26.7%", batchCount: 13, typicalExamples: "未记录持续胎心监护开始时间；15号早上少胎心记录；少一次胎心", automationTier: "L1", notes: "对应 R-DC-01、R-DC-03" },
  { seqNo: 57, docTypeName: "待产单", name: "转科/转产房/接手术室记录缺失", historicalCount: 40, batchPct: "24.8%", batchCount: 14, typicalExamples: "转病区未记录；转产后无记录；无转科时间", automationTier: "L1", notes: "转科记录必填与跨文书比对" },
  { seqNo: 58, docTypeName: "待产单", name: "与医嘱/产程单时间不符", historicalCount: 18, batchPct: "11.2%", batchCount: 8, typicalExamples: "与医嘱时间不符；与产程单冲突；持续时间与停无医嘱", automationTier: "L1", notes: "跨文书时间一致性" },
  { seqNo: 59, docTypeName: "待产单", name: "入院/交接胎心未记录", historicalCount: 17, batchPct: "10.6%", batchCount: 9, typicalExamples: "入院未记录胎心；入院未录胎心", automationTier: "L1", notes: "对应 R-DC-02" },
  { seqNo: 60, docTypeName: "待产单", name: "表头/年份/时间录入错误", historicalCount: 16, batchPct: "9.9%", batchCount: 11, typicalExamples: "无表头；年份录入错误；少记录", automationTier: "L1", notes: "对应 R-ALL-01" },
  { seqNo: 61, docTypeName: "待产单", name: "其他记录问题", historicalCount: 12, batchPct: "7.5%", batchCount: 7, typicalExamples: "少记一次；不需建立单子", automationTier: "L3", notes: "进入人工检查清单" },
  { seqNo: 62, docTypeName: "待产单", name: "预产期/孕产史/既往史等基本信息错误", historicalCount: 6, batchPct: "3.7%", batchCount: 5, typicalExamples: "没写眉兰；生育史错误；GPAL错误", automationTier: "L2", notes: "基本信息完整性提示" },
  { seqNo: 63, docTypeName: "待产单", name: "出入量未总结/记录", historicalCount: 5, batchPct: "3.1%", batchCount: 4, typicalExamples: "先总出入量再接去手术室；7点先写小结再写总结；未总结出入量", automationTier: "L2", notes: "出入量小结与总结顺序提示" },

  { seqNo: 64, docTypeName: "核查单", name: "漏项/空项/未填全", historicalCount: 64, batchPct: "32.2%", batchCount: 15, typicalExamples: "漏项；未填全；特殊情况空项", automationTier: "L1", notes: "核查单五段必填检查" },
  { seqNo: 65, docTypeName: "核查单", name: "勾选错误(备血/抗生素/缩宫素/母乳/皮肤接触)", historicalCount: 28, batchPct: "14.1%", batchCount: 14, typicalExamples: "勾选错误；准备接产，少勾选；单胎经产妇未勾选", automationTier: "L2", notes: "勾选区域判读" },
  { seqNo: 66, docTypeName: "核查单", name: "医师工号/签名问题", historicalCount: 22, batchPct: "11.1%", batchCount: 12, typicalExamples: "大夫未签字；产后2小时少医师签字；大夫工号录错", automationTier: "L2", notes: "签名区域判空+人员名册工号对照" },
  { seqNo: 67, docTypeName: "核查单", name: "其他记录问题", historicalCount: 22, batchPct: "11.1%", batchCount: 9, typicalExamples: "采血气针状态；选项点错，已改；未写产时产后", automationTier: "L3", notes: "进入人工检查清单" },
  { seqNo: 68, docTypeName: "核查单", name: "临产/核查时间错误", historicalCount: 20, batchPct: "10.1%", batchCount: 10, typicalExamples: "临产时间错；临产时间错与分娩记录不一致", automationTier: "L1", notes: "跨文书临产时间一致性" },
  { seqNo: 69, docTypeName: "核查单", name: "合并症/并发症/特殊情况漏登", historicalCount: 13, batchPct: "6.5%", batchCount: 9, typicalExamples: "诊断不对；确认临产信息不完整；经产妇写初产妇", automationTier: "L3", notes: "临床诊断核查，可由大模型辅助" },
  { seqNo: 70, docTypeName: "核查单", name: "整份未建/未建立", historicalCount: 12, batchPct: "6.0%", batchCount: 9, typicalExamples: "顺转剖未建核查单；未建", automationTier: "L1", notes: "对应 R-HC-01（经人工确认未建后记为问题）" },
  { seqNo: 71, docTypeName: "核查单", name: "产后2h核查未建/未录", historicalCount: 10, batchPct: "5.0%", batchCount: 6, typicalExamples: "产后2小时未录；产后2小时未录入；产后2未建", automationTier: "L1", notes: "对应 R-HC-01" },
  { seqNo: 72, docTypeName: "核查单", name: "操作者与清点者同一人", historicalCount: 2, batchPct: "1.0%", batchCount: 2, typicalExamples: "操作者清点者一个人；操作者和清点者同一人", automationTier: "L1", notes: "同人禁止规则" },

  { seqNo: 73, docTypeName: "护理单", name: "疼痛评估缺失", historicalCount: 17, batchPct: "77.3%", batchCount: 3, typicalExamples: "再评估分值不能和原来一样；无疼痛评估；开全/分娩2h无疼痛评估", automationTier: "L1", notes: "对应 R-TW-03、R-TW-04" },
  { seqNo: 74, docTypeName: "护理单", name: "出入量/入院护理记录缺失", historicalCount: 2, batchPct: "9.1%", batchCount: 2, typicalExamples: "无入院一般护理记录；无出入量", automationTier: "L1", notes: "必填护理记录检查" },
  { seqNo: 75, docTypeName: "护理单", name: "错别字", historicalCount: 1, batchPct: "4.5%", batchCount: 1, typicalExamples: "有错别字", automationTier: "L3", notes: "可由大模型语义检查辅助" },
  { seqNo: 76, docTypeName: "护理单", name: "其他记录问题", historicalCount: 1, batchPct: "4.5%", batchCount: 1, typicalExamples: "其他护理记录描述问题", automationTier: "L3", notes: "进入人工检查清单" },

  { seqNo: 77, docTypeName: "体征单", name: "血压tid未勾选/漏记", historicalCount: 30, batchPct: "26.1%", batchCount: 13, typicalExamples: "tid血压未勾选心电显示；BP tid 心电显示未划够", automationTier: "L1", notes: "对应 R-TZ-01、R-TZ-03" },
  { seqNo: 78, docTypeName: "体征单", name: "体温未按2h/频次监测", historicalCount: 30, batchPct: "26.1%", batchCount: 12, typicalExamples: "体温未2h监测；少体温；体温4-2-2无痛", automationTier: "L1", notes: "对应 R-TW-05" },
  { seqNo: 79, docTypeName: "体征单", name: "心电监护未勾选/无医嘱", historicalCount: 23, batchPct: "20.0%", batchCount: 11, typicalExamples: "持续心电未勾选；心电显示漏画✓；心电未打钩", automationTier: "L2", notes: "对应 R-TZ-02" },
  { seqNo: 80, docTypeName: "体征单", name: "单次时段漏记录", historicalCount: 15, batchPct: "13.0%", batchCount: 8, typicalExamples: "少记录；少录入；少2:00的生命体征", automationTier: "L1", notes: "固定时点检查" },
  { seqNo: 81, docTypeName: "体征单", name: "血氧漏记", historicalCount: 4, batchPct: "3.5%", batchCount: 4, typicalExamples: "漏记血氧；六点血氧未录；1.9无血氧", automationTier: "L1", notes: "心电监护时血氧必填" },
  { seqNo: 82, docTypeName: "体征单", name: "数值/时间错误", historicalCount: 3, batchPct: "2.6%", batchCount: 3, typicalExamples: "25号17:00生命体征？；和医嘱时间不符", automationTier: "L2", notes: "数值范围与时间提示" },
  { seqNo: 83, docTypeName: "体征单", name: "分娩后2h体征未录", historicalCount: 3, batchPct: "2.6%", batchCount: 2, typicalExamples: "未记录到分娩后两小时；产后两小时未录生命体征；分娩后少录一小时", automationTier: "L1", notes: "分娩后2h连续体征检查" },
  { seqNo: 84, docTypeName: "体征单", name: "其他记录问题", historicalCount: 3, batchPct: "2.6%", batchCount: 3, typicalExamples: "18:30录心率；生命体征单不全；8分无止疼", automationTier: "L3", notes: "进入人工检查清单" },

  { seqNo: 85, docTypeName: "血糖单", name: "餐后/空腹血糖漏测漏记", historicalCount: 39, batchPct: "53.4%", batchCount: 14, typicalExamples: "餐后血糖记录错；空腹血糖备注错；新生儿18:50血糖未记录", automationTier: "L1", notes: "对应 R-XT-01" },
  { seqNo: 86, docTypeName: "血糖单", name: "执行者/签名与医嘱不一致", historicalCount: 20, batchPct: "27.4%", batchCount: 9, typicalExamples: "与医嘱不符合；接医嘱时间与新生儿血糖记录不符合；测量和记录人员不相符", automationTier: "L2", notes: "签名与医嘱执行人比对" },
  { seqNo: 87, docTypeName: "血糖单", name: "时间段错误", historicalCount: 6, batchPct: "8.2%", batchCount: 5, typicalExamples: "血糖时间段写错；餐后血糖时间错", automationTier: "L2", notes: "空腹/餐后2h/随机时段校验" },
  { seqNo: 88, docTypeName: "血糖单", name: "其他记录问题", historicalCount: 4, batchPct: "5.5%", batchCount: 4, typicalExamples: "22号18点血糖？", automationTier: "L3", notes: "进入人工检查清单" },
  { seqNo: 89, docTypeName: "血糖单", name: "无医嘱多测或医嘱不符", historicalCount: 1, batchPct: "1.4%", batchCount: 1, typicalExamples: "7:29随机血糖无医嘱", automationTier: "L2", notes: "医嘱与血糖记录双向核对" },

  { seqNo: 90, docTypeName: "病重单", name: "下病重无生命体征", historicalCount: 21, batchPct: "51.2%", batchCount: 12, typicalExamples: "接班无生命体征；刚下病重无生命体征；病重接班少评估", automationTier: "L1", notes: "对应 R-BZ-01" },
  { seqNo: 91, docTypeName: "病重单", name: "接班评估缺失", historicalCount: 6, batchPct: "14.6%", batchCount: 6, typicalExamples: "白接班无评估，夜接班无记录病情；未评估8:00；评估和正文顺序错", automationTier: "L1", notes: "白/夜班接班评估检查" },
  { seqNo: 92, docTypeName: "病重单", name: "出入量无小结/入量未计", historicalCount: 5, batchPct: "12.2%", batchCount: 5, typicalExamples: "出入量无总结；接手术无出入量；安宝入量错", automationTier: "L2", notes: "出入量计算与特殊用药入量提示" },
  { seqNo: 93, docTypeName: "病重单", name: "其他记录问题", historicalCount: 4, batchPct: "9.8%", batchCount: 4, typicalExamples: "特殊病情记录核查", automationTier: "L3", notes: "进入人工检查清单" },
  { seqNo: 94, docTypeName: "病重单", name: "大小便性状/颜色未记录", historicalCount: 4, batchPct: "9.8%", batchCount: 4, typicalExamples: "尿量未标记性状；大便量无性状颜色；小便无性状", automationTier: "L1", notes: "大小便性状颜色必填检查" },
];
