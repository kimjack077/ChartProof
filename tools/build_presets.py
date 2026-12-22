"""生成预置数据：现场勾选表对照项、字段名称、词典、规则台账。

用法：
    .venv/Scripts/python tools/build_presets.py

输出到 src/chartproof/presets/：
    check_items.json   94 项现场抽查勾选表（人工检查清单的来源）
    field_names.json   字段编码 → 中文名
    dictionaries.json  预置词典（只含历年汇总和勾选表中出现的词）
    rules.json         规则台账第二层：具体规则（生成时用规则模型逐条校验）

所有条目状态均为“待科室确认”，规则参数采用历年汇总的默认说法。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from chartproof.core.rules.model import Rule  # noqa: E402

OUT = ROOT / "src" / "chartproof" / "presets"

# --------------------------------------------------------------------------- 94 项现场勾选表
# (文书, 检查项, 怎么查, 问题类型序号, 覆盖的自动规则)
CHECK_ITEMS = [
    ("TW", "入院当日 T/P/R/Bp 齐全", "按日期逐点数T/P/R/BP；重点看入院首日是否整行为空", [3], ["R-TW-01"]),
    ("TW", "分娩日、手术日生命体征齐全", "看分娩当日、手术当日、换页那一行是否整行为空", [3], ["R-TW-07"]),
    ("TW", "术后3天 7点体温有记录", "术后3天7点须有体温", [3], ["R-TW-08"]),
    ("TW", "疼痛评分：入院·术前·分娩·开全·产后2h", "逐点核对各时点是否有疼痛评分", [1], ["R-TW-03", "R-TW-10"]),
    ("TW", "疼痛≥4分有止痛措施并复评", "有评分还要看“止痛措施”和复评是否填", [1], ["R-TW-04"]),
    ("TW", "体重：入院·分娩日·手术日·换页", "看是否有体重值；换页处是否记录", [4], ["R-TW-06", "R-TW-13"]),
    ("TW", "卧床/平车如实填写，不编体重数", "卧床不能测应写“卧床”而不是编数字", [4], []),
    ("TW", "大便次数与量成对，每日有记录", "凡有“大便次数”必须有大便量，反之亦然", [2], ["R-TW-02"]),
    ("TW", "出入量有总量，不足24h已注明", "看24小时出入量是否有总量和时间", [9], []),
    ("TW", "无痛/术后每2h体温不断点", "从无痛开始时间或手术结束时间起，逐2小时核对体温是否断点", [11], ["R-TW-05", "R-TW-12"]),
    ("TW", "tid血压勾选心电显示、脉搏短绌", "看tid血压每一行是否勾“心电显示”；有脉搏短绌须有标注", [10], ["R-TW-09"]),
    ("TW", "新生儿转科时间与新生儿单一致", "新生儿转儿科时间要与新生儿单/医嘱一致", [6], ["R-X-05"]),
    ("TW", "出院前 VTE·自理能力评估", "出院当日必须有VTE评估、自理能力评分", [6], ["R-TW-14"]),

    ("YZ", "临时医嘱逐条有护士签字与时间", "把当日临嘱全列出来，逐条看有无签字；急查、胎心监护、导尿、宫颈封闭、备皮最容易漏", [12], ["R-YZ-01", "R-YZ-02"]),
    ("YZ", "检查医嘱已接：B超·心彩·合血·血气·糖化", "逐项核对是否接了医嘱，未做的是否取消", [13], ["R-YZ-08"]),
    ("YZ", "会诊医嘱已接，未到有说明", "会诊未到要有“未到”说明，不能空着", [15], ["R-YZ-04"]),
    ("YZ", "用药医嘱已接：缩宫素·卡孕栓·米索·头孢·吸氧", "逐项核对是否接了医嘱", [13], ["R-YZ-08"]),
    ("YZ", "新生儿医嘱改到正确婴儿，无重复/覆盖", "看医嘱对象是“婴儿1”还是“大人”；常见错改、产后覆盖、重复开立", [14], ["R-YZ-05"]),
    ("YZ", "接医嘱=执行=记录，姓名工号一致", "同一操作不能出现两个人名", [16], ["R-YZ-06"]),
    ("YZ", "未做检查已取消、停用药已停嘱", "地米未取消、头孢未停等，记录后反馈医生并留整改痕迹", [18], []),
    ("YZ", "接生与护婴不是同一人", "看接生医嘱和护婴医嘱的签名是否同一人", [12], ["R-YZ-07"]),

    ("FM", "卡孕栓途径剂量时间对（非“肠线”）", "逐例看卡孕栓记录：途径、剂量、时间", [20], ["R-FM-01"]),
    ("FM", "手术名称完整：会阴裂伤缝合·清宫", "要有名称和操作者，不能空项", [21], ["R-FM-03"]),
    ("FM", "诊断全：巨大儿·急产·绕颈·产后出血", "按分娩情况反推应有诊断：出生体重≥4000g要有巨大儿、总产程短要有急产", [19], ["R-FM-02"]),
    ("FM", "裂伤、球拍胎盘、胎窘、死胎已下诊断", "按分娩情况反推应有诊断", [19], ["R-FM-02"]),
    ("FM", "缩宫素、益母草途径剂量已写", "缩宫素入液静滴途径、益母草是否勾选", [27], ["R-FM-04"]),
    ("FM", "规律宫缩·破膜·分娩日期与核查单一致", "必须与核查单、产程单一致；分娩日期易错", [22], ["R-X-01", "R-X-03", "R-X-06"]),
    ("FM", "产后2h膀胱充盈度已评估", "是否排尿、充盈度", [23], ["R-FM-05"]),
    ("FM", "接生、巡回手写签名，接生≠护婴", "打印体名字不算手写签名；同一人签接生和护婴为不合格", [24], ["R-FM-06", "R-FM-07"]),
    ("FM", "羊水·胎位·体重与新生儿单一致", "羊水度数、胎方位、新生儿体重两边必须一致", [28], ["R-X-04", "R-X-07"]),
    ("FM", "出院评估单、手术返回交接单已签", "须整批核查", [29], []),

    ("CC", "预产期与入院记录一致（三单同）", "产程单、催产单、待产单三处预产期要一致", [32], ["R-X-02"]),
    ("CC", "每次查体有先露位置，开全必写", "还要看检查方式（阴道/肛门）是否写", [30], ["R-CC-01"]),
    ("CC", "各阶段宫颈硬度已记，开全后不记韧度", "开全后仍记录韧度也属错误，两个方向都要看", [31], ["R-CC-06"]),
    ("CC", "胎心按频次记，不漏记不重复", "按q1h/q2h核对；胎心监护时间要与医嘱一致", [34], ["R-DC-03"]),
    ("CC", "每次宫缩记录同步评估小便", "每次记录宫缩时应同时评估小便；2h未解要导尿并记录", [35], ["R-CC-03"]),
    ("CC", "破水时间·自破或人工·羊水性状", "与待产单、分娩单破膜时间一致；羊水度数要评估并记录", [36], ["R-X-01"]),
    ("CC", "宫缩间隔与催产单一致", "同一时点两张单的宫缩间隔、持续时间不能矛盾", [38], []),
    ("CC", "无痛开始与追加时间，不重复记", "重复记录一次也要算问题", [39], []),
    ("CC", "转入产房、接手术室时间有记录", "缺转入时间、缺接手术室时间，导致时间链断裂", [40], ["R-CC-02", "R-CC-05"]),
    ("CC", "胎次完整，胎位与分娩单一致", "胎次要写全", [33, 43], ["R-CC-04", "R-X-07"]),

    ("CY", "预产期与产程单一致", "三单联查，错一处即算", [42], ["R-X-02"]),
    ("CY", "破膜状态与产程单一致", "未破写成已破、或反之", [47], ["R-X-01"]),
    ("CY", "滴数浓度剂量随调整更新", "停滴后仍写剂量滴数是高频错误", [45], []),
    ("CY", "停滴有停止时间，不再写剂量", "停催产素须写停止时间，不能只写“停”", [45], ["R-CY-01"]),
    ("CY", "宫缩间隔与产程单相符", "多处记录错误、与产程单不符", [44], []),
    ("CY", "开全至胎儿娩出有胎心记录", "这一段最易整段无胎心记录", [48], ["R-DC-03"]),
    ("CY", "每2h评估膀胱/小便", "催产全程每2h评估小便", [46], ["R-CC-03", "R-CY-02"]),

    ("XSE", "1/5/10分钟 Apgar 齐全", "5分钟未评分是首位问题", [51], ["R-XSE-01"]),
    ("XSE", "正压通气或评9分有复苏记录及医嘱", "评9分要有复苏记录和医嘱", [51], []),
    ("XSE", "转科时间·原因·医嘱三者齐全一致", "有时间无医嘱、有时间无原因都算", [50], ["R-XSE-02"]),
    ("XSE", "医嘱执行人=护婴=新生儿单签名", "三者须一致", [52], []),
    ("XSE", "孕周·孕产次·体重与登记一致", "体重与体温单/分娩单不符", [53], ["R-X-04", "R-X-08"]),
    ("XSE", "畸形描述与查体、分娩单一致", "描述要与分娩单、查体一致", [53], []),
    ("XSE", "腕带·脚印手印·皮肤接触如实勾选", "转儿科仍勾皮肤接触属于错误", [55], []),

    ("DC", "入院即刻有胎心记录", "“入院未记录胎心”是稳定高频项", [59], ["R-DC-02"]),
    ("DC", "胎心间隔≤4h，夜班21点/6点不缺", "按时间轴排胎心，找超过4小时的空档；夜间转入患者是漏记高发人群", [56], ["R-DC-01", "R-DC-03"]),
    ("DC", "转病区·转产房·转产后·接手术时间齐全", "无转入产后记录、无接手术室时间、无转病区记录，导致时间链断裂", [57], ["R-CC-02", "R-CC-05"]),
    ("DC", "转产后先总结出入量再接手术", "出入量无尿量也是问题", [63], []),
    ("DC", "胎监·吸氧·接手术时间与医嘱一致", "与医嘱对不上即为问题", [58], []),
    ("DC", "预产期·GPAL·既往史·过敏史完整", "剖宫产既往史未写、过敏史未写", [62], ["R-DC-04"]),
    ("DC", "表头·年份·入院时间无错录", "曾出现年份录成2000年、无表头", [60], ["R-ALL-01"]),
    ("DC", "胎心同页记录胎动/宫缩", "只有胎心无胎动/宫缩", [37], []),

    ("HC", "应建已建：接产·产后2h·顺转剖", "先查有无，再查内容", [70, 71], ["R-HC-01"]),
    ("HC", "表头·临产·接产·产后2h·特殊情况无空项", "逐栏过一遍，五段都要有内容", [64], ["R-HC-02"]),
    ("HC", "临产时间与分娩记录、规律宫缩一致", "须与分娩单、产程单三方一致", [68], ["R-X-06"]),
    ("HC", "医师工号·签名·姓名显示正确", "只显示工号不显示姓名、工号录错、大夫未签字、操作员选错", [66], ["R-HC-03", "R-HC-04"]),
    ("HC", "备血·抗菌药物·缩宫素勾选准确", "勾错、未准备却勾已备", [65], []),
    ("HC", "母乳喂养·皮肤接触·血气针勾选准确", "转儿科仍勾母乳/皮肤接触", [65], []),
    ("HC", "合并症/并发症/特殊情况已登记", "有甲亢、GBS+、胎窘等未在特殊情况/交接栏体现", [69], []),
    ("HC", "操作者与清点者不是同一人", "器械/纱布清点两人签名不能重复", [72], ["R-HC-05"]),
    ("HC", "出血多·血肿·复查B超已医师交接", "需在核查单标注并交接", [67], []),

    ("HL", "潜伏期·开全·产后2h疼痛评估", "疼痛缺失集中在“开全”“分娩后2h”", [73], ["R-TW-03"]),
    ("HL", "无痛后半小时疼痛评估", "逐点核对", [73], ["R-TW-11"]),
    ("HL", "再评估分值与上次不同且有干预", "同一分值连续出现且无干预记录，视为未真实评估", [73], ["R-TW-04"]),
    ("HL", "入院一般护理记录、出入量完整", "无入院一般护理记录、无出入量", [74], ["R-HL-01"]),

    ("TZ", "无痛/术后每2h体温", "从无痛/手术结束起按2小时核对，最易整段缺失", [78], ["R-TW-05", "R-TW-12"]),
    ("TZ", "tid血压三次齐全并勾选", "每班三次血压，缺一次即为漏记；勾选与数值要对应", [77], ["R-TZ-01", "R-TZ-03"]),
    ("TZ", "心电监护已勾选且有医嘱", "有心电记录无医嘱、有医嘱未勾“心电显示”", [79], ["R-TZ-02"]),
    ("TZ", "心电监测有指脉氧/血氧", "常见只有心率无血氧", [81], ["R-TZ-04"]),
    ("TZ", "分娩后连续记录至2h", "产后2h必须有完整生命体征，不能只到分娩即刻", [83], ["R-TZ-06"]),
    ("TZ", "0点·7点·15点·21点固定时点不缺", "按时点列缺项清单，固定时点缺失最常见", [80], ["R-TZ-05"]),
    ("TZ", "产后2h血压与分娩单一致", "产后2h血压与分娩单不符", [82], []),

    ("XT", "空腹·三餐后2h·睡前·随机齐全", "逐餐核对；“未进食”也要记录说明", [85], ["R-XT-01"]),
    ("XT", "时间段标注正确，不混用", "随机血糖标成餐后", [87], []),
    ("XT", "执行人=记录人=签名（含工号）", "三人不一致是第2位问题", [86], []),
    ("XT", "无医嘱不多测，有医嘱不漏测", "医嘱与记录时间不符", [89], ["R-XT-02"]),
    ("XT", "新生儿血糖已记、用对婴儿", "新生儿有医嘱未录数值", [85], []),

    ("BZ", "下病重/转ICU即刻体征+首次小结", "“下病重无生命体征”“无首次小结”历年首位", [90], ["R-BZ-01"]),
    ("BZ", "每班（含夜班接班）有评估", "接班不评估、夜班无病情记录", [91], ["R-BZ-02"]),
    ("BZ", "大小便有量有性状颜色", "只写量不写性状颜色", [94], ["R-BZ-03", "R-BZ-04"]),
    ("BZ", "出入量有小结，硫酸镁/三联已计入", "硫酸镁、三联液体未计入量", [92], []),
    ("BZ", "输血时间血压与医嘱一致", "输血记录单血压录错、时间与医嘱不符", [93], []),
    ("BZ", "转产后停止病重记录", "已转产后仍有病重记录", [90], ["R-BZ-05"]),
]

# --------------------------------------------------------------------------- 字段编码 → 中文名
FIELD_NAMES = {
    # 表头与通用
    "patient_name": "姓名", "inpatient_no": "住院号", "department": "科室", "bed_no": "床号", "age": "年龄",
    "admission_date": "入院日期", "admission_datetime": "入院时间", "page_date": "日期",
    # 体温单
    "adm_T": "入院体温", "adm_P": "入院脉搏", "adm_R": "入院呼吸", "adm_Bp": "入院血压",
    "dlv_T": "分娩/手术日体温", "dlv_P": "分娩/手术日脉搏", "dlv_R": "分娩/手术日呼吸", "dlv_Bp": "分娩/手术日血压",
    "temperature_times": "体温记录时间", "temperature": "体温", "weight_admission": "入院体重", "weight_delivery": "分娩当日体重",
    "weight_surgery_day": "手术当日体重", "weight": "体重", "stool_count": "大便次数", "stool_amount": "大便量",
    "pain_score": "疼痛评分", "pain_measure": "止痛措施", "pain_time": "疼痛评估时间", "pain_admission": "入院疼痛评分",
    "pain_preop": "术前疼痛评分", "pain_delivery": "分娩疼痛评分", "pain_full": "开全疼痛评分", "pain_post2h": "产后2小时疼痛评分",
    "pain_analgesia_30m": "无痛后半小时疼痛评分", "bp_tid_ecg_check": "血压 tid 心电显示勾选", "vte_assessment": "VTE 评估",
    "selfcare_assessment": "自理能力评估", "newborn_transfer_time": "新生儿转科时间", "intake_total": "24小时出入量总量",
    # 医嘱单
    "order_datetime": "医嘱时间", "order_content": "医嘱内容", "order_frequency": "频次", "order_start": "开始时间", "order_stop": "停止时间",
    "order_status": "医嘱状态", "exec_datetime": "执行时间", "nurse_sign": "执行护士签名", "order_nurse_sign": "接医嘱护士签名",
    "doctor_sign": "医师签名", "accoucheur_sign": "接生者签名", "baby_nurse_sign": "护婴者签名", "circulator_sign": "巡回者签名",
    # 分娩单
    "labor_onset_time": "规律宫缩时间", "rom_time": "破膜时间", "delivery_time": "分娩时间", "delivery_mode": "分娩方式",
    "fetal_position": "胎位", "amniotic_fluid": "羊水", "birth_weight": "出生体重", "gestational_weeks": "孕周", "gravida_para": "孕产次",
    "diagnosis": "诊断", "operation_names": "手术/操作名称", "drug_name": "药名", "drug_route": "给药途径", "drug_dose": "剂量",
    "bladder_assessment_post2h": "产后2小时膀胱评估",
    # 产程单 / 待产单 / 催产单
    "edc": "预产期", "gpa": "孕产史（GPAL）", "past_history": "既往史", "allergy_history": "过敏史", "exam_time": "查体时间",
    "cervix_dilation": "宫口开大", "fetal_station": "先露位置", "exam_method": "检查方式", "cervix_consistency": "宫颈韧度/硬度",
    "fh_time": "胎心记录时间", "fh_value": "胎心率", "fh_admission": "入院胎心", "fetal_movement": "胎动", "contraction": "宫缩",
    "bladder_assessment": "膀胱/小便评估", "voiding_time": "小便评估时间", "transfer_labor_room_time": "转入产房时间",
    "to_or_time": "接手术室时间", "transfer_dept_time": "转科时间", "analgesia_start": "无痛开始时间", "analgesia_dose": "无痛剂量",
    "rom_status": "破膜状态", "oxytocin_start": "催产开始时间", "oxytocin_status": "滴注状态", "stop_time": "停滴时间",
    "oxytocin_dose": "缩宫素剂量", "oxytocin_drops": "滴数", "oxytocin_concentration": "浓度", "contraction_interval": "宫缩间隔",
    "surgery_end": "手术结束时间", "intake_output_summary": "出入量总结",
    # 新生儿单
    "birth_time": "出生时间", "sex": "性别", "apgar1": "Apgar 1分钟评分", "apgar5": "Apgar 5分钟评分", "apgar10": "Apgar 10分钟评分",
    "resuscitation": "复苏记录", "transfer_time": "转科时间", "transfer_reason": "转科原因", "transfer_order": "转科医嘱",
    "malformation_desc": "畸形描述", "wristband_check": "腕带勾选", "footprint_check": "脚印手印勾选", "skin_contact_check": "皮肤接触勾选",
    # 核查单
    "doctor_no": "医师工号", "doctor_name": "医师姓名", "operator_sign": "操作者签名", "counter_sign": "清点者签名",
    "special_situation": "特殊情况", "hc_header": "核查单表头", "hc_labor": "临产段", "hc_delivery": "接产段", "hc_post2h": "产后2小时段",
    "hc_special": "特殊情况段", "prep_blood_check": "提前备血勾选", "antibiotic_check": "抗菌药物勾选", "oxytocin_prep_check": "缩宫素准备勾选",
    "breastfeeding_check": "母乳喂养勾选", "skin_contact_check_hc": "皮肤接触勾选", "abg_check": "血气针勾选",
    # 护理单 / 体征单 / 血糖单
    "nursing_note": "护理记录", "record_time": "记录时间", "heart_rate": "心率", "pulse": "脉搏", "resp_rate": "呼吸",
    "blood_pressure": "血压", "spo2": "血氧饱和度", "ecg_monitor_check": "心电监护勾选", "bp_time": "血压记录时间",
    "vital_time": "生命体征记录时间", "record_start": "记录开始时间", "record_end": "记录结束时间",
    "glu_date": "日期", "glu_fasting": "空腹血糖", "glu_post_breakfast": "早餐后2小时血糖", "glu_post_lunch": "午餐后2小时血糖",
    "glu_post_dinner": "晚餐后2小时血糖", "glu_bedtime": "睡前血糖", "glu_random": "随机血糖", "glucose_time": "血糖测量时间",
    # 病重单
    "critical_start": "下病重时间", "vs_T": "体温", "vs_P": "脉搏", "vs_R": "呼吸", "vs_Bp": "血压", "first_assessment": "首次评估/小结",
    "shift_assessment_time": "接班评估时间", "intake_amount": "入量", "output_amount": "出量", "urine_amount": "尿量", "urine_character": "小便性状颜色",
    "stool_character": "大便性状颜色", "last_record_time": "末次记录时间", "postpartum_transfer_time": "转产后时间",
}

# --------------------------------------------------------------------------- 词典（只收录资料中出现的词）
ROUTES_KAYANSHUAN = ["舌下含服", "口服", "肌注", "直肠给药"]
DICTIONARIES = [
    # 给药途径词典：词条 = 药名；允许取值 = 给药途径
    {"dict_type": "drug_route", "term": "卡孕栓", "aliases": ["卡前列甲酯栓"], "attrs": {"allowed": ROUTES_KAYANSHUAN}, "note": "不得出现“肠线”等写法"},
    {"dict_type": "drug_route", "term": "缩宫素", "aliases": ["催产素"], "attrs": {"allowed": ["入液静滴", "静滴", "肌注", "肌肉注射"]}, "note": "缩宫素入液静滴途径；HIS 实际写法“肌肉注射”视同“肌注”"},
    {"dict_type": "drug_route", "term": "益母草", "aliases": [], "attrs": {"allowed": []}, "note": "途径未在资料中给出，待科室补充"},
    {"dict_type": "drug_route", "term": "米索", "aliases": ["米索前列醇"], "attrs": {"allowed": []}, "note": "待科室补充"},
    # 医嘱项目词典：用于按医嘱频次核对记录
    {"dict_type": "order_terms", "term": "胎心监测", "aliases": ["胎心监护", "持续胎心监护", "胎心"], "attrs": {"records": ["fh_time"]}},
    {"dict_type": "order_terms", "term": "测血压", "aliases": ["血压监测", "BP tid", "测血压 tid"], "attrs": {"records": ["bp_time"]}},
    {"dict_type": "order_terms", "term": "血糖监测", "aliases": ["测血糖", "末梢血糖", "血糖"], "attrs": {"records": ["glucose_time"]}},
    {"dict_type": "order_terms", "term": "会诊", "aliases": ["call_doctor"], "attrs": {}},
    # 频次代码：间隔分钟数或每日次数
    {"dict_type": "frequency_codes", "term": "qd", "aliases": ["QD"], "attrs": {"per_day": 1}},
    {"dict_type": "frequency_codes", "term": "bid", "aliases": ["BID"], "attrs": {"per_day": 2}},
    {"dict_type": "frequency_codes", "term": "tid", "aliases": ["TID"], "attrs": {"per_day": 3}},
    {"dict_type": "frequency_codes", "term": "qid", "aliases": ["QID"], "attrs": {"per_day": 4}},
    {"dict_type": "frequency_codes", "term": "q1h", "aliases": ["Q1H"], "attrs": {"every_minutes": 60}},
    {"dict_type": "frequency_codes", "term": "q2h", "aliases": ["Q2H"], "attrs": {"every_minutes": 120}},
    {"dict_type": "frequency_codes", "term": "q4h", "aliases": ["Q4H"], "attrs": {"every_minutes": 240}},
    {"dict_type": "frequency_codes", "term": "q6h", "aliases": ["Q6H"], "attrs": {"every_minutes": 360}},
    {"dict_type": "frequency_codes", "term": "q8h", "aliases": ["Q8H"], "attrs": {"every_minutes": 480}},
    {"dict_type": "frequency_codes", "term": "qn", "aliases": ["QN", "每晚"], "attrs": {"per_day": 1}},
    {"dict_type": "frequency_codes", "term": "prn", "aliases": ["PRN", "必要时"], "attrs": {}},
    {"dict_type": "frequency_codes", "term": "st", "aliases": ["ST", "即刻"], "attrs": {}},
    # 同义词
    {"dict_type": "synonyms", "term": "破膜", "aliases": ["破水", "胎膜破裂"], "attrs": {}},
    # 不应出现的写法
    {"dict_type": "forbidden_terms", "term": "肠线", "aliases": [], "attrs": {"context": "卡孕栓给药途径"}, "note": "“舌下”误写等情况之外的错误途径"},
    {"dict_type": "forbidden_terms", "term": "设下", "aliases": [], "attrs": {"context": "舌下"}, "note": "“舌下”的错别字"},
    # 视同已填的说明
    {"dict_type": "special_values", "term": "卧床", "aliases": ["平车"], "attrs": {"fields": ["weight_admission", "weight_delivery", "weight_surgery_day"]}},
    {"dict_type": "special_values", "term": "未进食", "aliases": [], "attrs": {"fields": ["glu_fasting", "glu_post_breakfast", "glu_post_lunch", "glu_post_dinner", "glu_bedtime"]}},
]

# --------------------------------------------------------------------------- 规则
PROBLEM_COUNTS = {p["no"]: p["count"] for p in json.loads((OUT / "problem_types.json").read_text(encoding="utf-8"))["problem_types"]}


def _severity(problem_types: list[int], tier: str) -> str:
    if tier == "L3":
        return "提示"
    top = max((PROBLEM_COUNTS.get(p, 0) for p in problem_types), default=0)
    return "严重" if top >= 60 else ("警告" if top >= 20 else "提示")


RULES: list[dict] = []


def R(
    no: str,
    name: str,
    pts: list[int],
    cond: dict,
    *,
    docs: list[str] | None = None,
    tier: str = "L1",
    out: str | None = None,
    premise: str = "",
    req_profile: list[str] | None = None,
    when: dict | None = None,
    fam: str | None = None,
    msg: str = "",
    sug: str = "",
    exc: list[dict] | None = None,
    basis: str = "",
    ai: str = "",
    sev: str | None = None,
) -> None:
    cond_type = cond["type"]
    if fam is None:
        fam = {"cross_doc_equal": "cross", "document_presence": "expected_doc", "order_frequency": "order_frequency", "fulltext_search": "fulltext"}.get(cond_type, "single")
    if out is None:
        out = {"L1": "issue", "L2": "review", "L3": "checklist"}[tier]
    if cond_type == "manual":
        cond = {"type": "manual"}
    RULES.append(
        {
            "rule_no": no,
            "name": name,
            "problem_types": pts,
            "rule_family": fam,
            "doc_types": docs or ["*"],
            "tier": tier,
            "output_kind": out,
            "severity": sev or _severity(pts, tier),
            "premise": premise,
            "requires_profile": req_profile or [],
            "profile_when": when,
            "condition": cond,
            "message": msg,
            "suggestion": sug,
            "exceptions": exc or [],
            "ai_assist": bool(ai),
            "ai_instruction": ai,
            "basis": basis,
            "preset_version": 1,
        }
    )


# ---- 通用与全文 ----
R("R-ALL-01", "年份或日期时间明显错误", [60, 7, 82],
  {"type": "fulltext_search", "patterns": [r"(?<!\d)(19\d{2}|20[01]\d)(?=\s*(?:[-/.]\s*\d{1,2}\s*[-/.]\s*\d{1,2}|年\s*(?:\d{1,2}\s*月)?))", r"(?<!\d)(20[3-9]\d|2[1-9]\d{2})(?=\s*(?:[-/.]\s*\d{1,2}\s*[-/.]\s*\d{1,2}|年\s*(?:\d{1,2}\s*月)?))"], "must": "absent"},
  premise="全文中出现明显不合理的年份（默认口径：早于 2020 年或晚于 2029 年），且位于完整日期中",
  msg="发现疑似错误年份“{hit}”，请核对", sug="核对日期年份，更正录入错误", basis="历年汇总《3-分文书查看重点》通用条目：年份明显错误（如录成 2000 年）；真实 HIS 文本层存在呼吸与血压合并的“1997/62”写法，故要求年份后为完整月日格式再判定")
R("R-ALL-90", "应有文书：所有病例", [70], {"type": "document_presence", "expected": ["TW", "YZ", "XSE"], "when": {}, "item_names": {"TW": "体温单", "YZ": "医嘱单", "XSE": "新生儿单"}},
  premise="历年批次中各类分娩方式的病例都普遍具备这三类文书", msg="应有文书缺失", basis="历年批次检查表统计（V7 6.9），待科室确认")
R("R-ALL-91", "应有文书：顺产", [70], {"type": "document_presence", "expected": ["FM", "CC", "HC", "TZ"], "when": {"delivery_mode": ["顺产"]}, "item_names": {"FM": "分娩单", "CC": "产程单", "HC": "核查单", "TZ": "体征单"}},
  req_profile=["delivery_mode"], premise="分娩方式为顺产", msg="应有文书缺失", basis="历年批次检查表统计（V7 6.9），待科室确认")
R("R-ALL-92", "应有文书：剖宫产", [70], {"type": "document_presence", "expected": ["DC"], "when": {"delivery_mode": ["剖宫产"]}, "item_names": {"DC": "待产单"}},
  req_profile=["delivery_mode"], premise="分娩方式为剖宫产", msg="应有文书缺失", basis="历年批次检查表统计（V7 6.9），待科室确认")

# ---- 体温单 ----
R("R-TW-01", "入院生命体征", [3], {"type": "required_empty", "fields": ["adm_T", "adm_P", "adm_R", "adm_Bp"]},
  docs=["TW"], premise="入院日期已确认且模板适用", msg="入院当日生命体征缺少：{fields}", sug="补齐入院当日体温、脉搏、呼吸、血压", basis="勾选表 体温单第1项")
R("R-TW-02", "大便记录成对", [2], {"type": "pair", "fields": ["stool_count", "stool_amount"]},
  docs=["TW"], premise="适用范围内的每一日", msg="第{row}行大便次数与大便量只填了一项", sug="大便次数与大便量须成对记录", basis="勾选表 体温单第8项")
R("R-TW-03", "疼痛评估时点缺失", [1, 73], {"type": "required_empty", "fields": ["pain_admission", "pain_delivery", "pain_full", "pain_post2h"]},
  docs=["TW", "HL"], req_profile=["delivery_mode"], premise="已确认分娩方式", msg="缺少疼痛评估：{fields}", sug="补齐相应时点的疼痛评分", basis="勾选表 体温单第4项、护理单第1项")
R("R-TW-04", "疼痛复评缺失", [1, 73], {"type": "followup_required", "trigger_field": "pain_score", "op": ">=", "value": 4, "measure_field": "pain_measure", "time_field": "pain_time"},
  docs=["TW", "HL"], premise="存在疼痛评分记录", msg="疼痛评分 {score} 分后未见复评，也无止痛措施记录", sug="评分≥4分必须有复评和止痛措施记录", basis="历年汇总 查看重点 体温单第2条")
R("R-TW-05", "无痛后体温频次", [11, 78], {"type": "frequency", "field": "temperature_times", "every_minutes": 120, "start_field": "analgesia_start", "tolerance_minutes": 20},
  docs=["TW", "TZ"], req_profile=["analgesia"], when={"analgesia": True}, premise="无痛分娩，自无痛开始时间起每 2 小时测体温",
  msg="无痛后每2小时体温缺少 {count} 个时点：{missing}", sug="补齐体温监测记录", basis="勾选表 体温单第10项、体征单第1项")
R("R-TW-06", "体重记录缺失", [4], {"type": "required_empty", "fields": ["weight_admission", "weight_delivery"], "ignore_values": ["卧床", "平车"]},
  docs=["TW"], req_profile=["delivery_mode"], premise="入院、分娩当日应有体重或“卧床”说明", msg="缺少体重记录：{fields}", sug="补齐体重；不能测量的如实写“卧床”", basis="勾选表 体温单第6项")
R("R-TW-07", "分娩/手术当日生命体征", [3, 8], {"type": "required_empty", "fields": ["dlv_T", "dlv_P", "dlv_R", "dlv_Bp"]},
  docs=["TW"], req_profile=["delivery_mode"], premise="分娩或手术当日", msg="分娩/手术当日生命体征缺少：{fields}", sug="补齐当日体温、脉搏、呼吸、血压", basis="勾选表 体温单第2项")
R("R-TW-08", "术后3天7点体温", [3], {"type": "frequency", "field": "temperature_times", "every_minutes": None, "per_day": None, "anchor_times": ["07:00"], "start_field": "surgery_end", "duration_minutes": 4321, "tolerance_minutes": 60},
  docs=["TW"], req_profile=["surgery"], when={"surgery": True}, premise="手术结束后 3 天内，每天 7 点应有体温记录",
  msg="术后7点体温缺少 {count} 个时点：{missing}", sug="补齐术后3天7点体温", basis="勾选表 体温单第3项")
R("R-TW-09", "tid血压勾选心电显示", [10], {"type": "region_presence", "field": "bp_tid_ecg_check", "expect": "present"},
  docs=["TW", "TZ"], tier="L2", premise="有 tid 血压记录", msg="第{row}行 tid 血压未勾选“心电显示”", sug="请核对并补勾“心电显示”", basis="勾选表 体温单第11项")
R("R-TW-10", "术前疼痛评估", [1], {"type": "required_empty", "fields": ["pain_preop"]},
  docs=["TW"], req_profile=["surgery"], when={"surgery": True}, premise="有手术", msg="缺少疼痛评估：{fields}", sug="补齐术前疼痛评分", basis="历年汇总 查看重点 体温单第2条")
R("R-TW-11", "无痛后半小时疼痛评估", [1, 73], {"type": "required_empty", "fields": ["pain_analgesia_30m"]},
  docs=["TW", "HL"], req_profile=["analgesia"], when={"analgesia": True}, premise="无痛分娩", msg="缺少疼痛评估：{fields}", sug="补齐无痛后半小时疼痛评分", basis="勾选表 护理单第2项")
R("R-TW-12", "术后体温频次", [11, 78], {"type": "frequency", "field": "temperature_times", "every_minutes": 120, "start_field": "surgery_end", "tolerance_minutes": 20},
  docs=["TW", "TZ"], req_profile=["surgery"], when={"surgery": True}, premise="手术结束后 2 小时内每 2 小时测体温",
  msg="术后每2小时体温缺少 {count} 个时点：{missing}", sug="补齐体温监测记录", basis="勾选表 体征单第1项")
R("R-TW-13", "手术当日体重", [4], {"type": "required_empty", "fields": ["weight_surgery_day"], "ignore_values": ["卧床", "平车"]},
  docs=["TW"], req_profile=["surgery"], when={"surgery": True}, premise="手术当日应有体重或“卧床”说明", msg="缺少体重记录：{fields}", sug="补齐手术当日体重", basis="勾选表 体温单第6项")
R("R-TW-14", "出院前VTE与自理能力评估", [6], {"type": "required_empty", "fields": ["vte_assessment", "selfcare_assessment"]},
  docs=["TW"], req_profile=["discharged"], when={"discharged": True}, premise="已出院", msg="出院前缺少评估：{fields}", sug="出院当日完成VTE、自理能力评估", basis="历年汇总 查看重点 体温单第9条")

# ---- 医嘱单 ----
R("R-YZ-01", "临时医嘱执行签名", [12], {"type": "region_presence", "field": "nurse_sign", "expect": "present"},
  docs=["YZ"], premise="有效且未取消的临时医嘱逐条核对", msg="第{row}行临时医嘱缺少执行护士签名", sug="补签执行护士", basis="勾选表 医嘱单第1项")
R("R-YZ-02", "临时医嘱执行时间", [12], {"type": "required_empty", "fields": ["exec_datetime"]},
  docs=["YZ"], premise="有效且未取消的临时医嘱逐条核对", msg="第{row}行临时医嘱缺少执行时间", sug="补填执行时间", basis="勾选表 医嘱单第1项")
R("R-YZ-03", "医嘱未接/未执行", [13], {"type": "text_match", "field": "order_status", "mode": "in", "values": ["未接", "未执行"]},
  docs=["YZ"], premise="医嘱单显示执行状态", msg="医嘱状态为“{value}”：{field}", sug="核对并执行或由医生取消", basis="历年汇总 查看重点 医嘱单第2条")
R("R-YZ-04", "会诊医嘱未接/未签", [15], {"type": "required_when", "when_field": "order_content", "contains_any": ["会诊"], "required_field": "exec_datetime"},
  docs=["YZ"], premise="医嘱内容含“会诊”", msg="第{row}行会诊医嘱“{when}”未见执行记录", sug="会诊医嘱须已接，未到须有“未到”说明", basis="勾选表 医嘱单第3项")
R("R-YZ-05", "新生儿医嘱归属", [14], {"type": "fulltext_search", "patterns": [r"婴儿\s*\d*", r"之[男女]"], "must": "absent"},
  docs=["YZ"], tier="L2", premise="医嘱单中出现新生儿医嘱", msg="本单含新生儿医嘱（“{hit}”），请核对是否改到正确婴儿、有无重复或被覆盖", sug="人工核对新生儿医嘱归属", basis="勾选表 医嘱单第5项")
R("R-YZ-06", "接医嘱者=执行者=记录者", [16], {"type": "person_relation", "left": "order_nurse_sign", "right": "nurse_sign", "relation": "same"},
  docs=["YZ"], tier="L2", premise="同一行有接医嘱签名与执行签名", msg="接医嘱签名与执行签名图样相似度 {similarity}，疑似不是同一人", sug="人工核对是否为同一人", basis="勾选表 医嘱单第6项")
R("R-YZ-07", "接生与护婴不是同一人", [12], {"type": "person_relation", "left": "accoucheur_sign", "right": "baby_nurse_sign", "relation": "different"},
  docs=["YZ"], tier="L2", premise="接生医嘱与护婴医嘱均有签名", msg="接生者与护婴者签名图样相似度 {similarity}，疑似同一人", sug="接生与护婴不得为同一人，请核对", basis="勾选表 医嘱单第8项")
R("R-YZ-08", "检查与用药医嘱未接", [13], {"type": "required_when", "when_field": "order_content", "contains_any": ["B超", "彩超", "心彩", "心脏彩超", "合血", "血气", "糖化", "缩宫素", "卡孕栓", "米索", "头孢", "吸氧"], "required_field": "exec_datetime"},
  docs=["YZ"], premise="检查、会诊、用药类医嘱逐项核对", msg="第{row}行医嘱“{when}”未见执行记录", sug="核对医嘱是否已接；未做的请医生取消", basis="勾选表 医嘱单第2、4项")

# ---- 分娩单 ----
R("R-FM-01", "卡孕栓用法词典", [20], {"type": "dictionary_match", "term_field": "drug_name", "value_field": "drug_route", "dict_type": "drug_route"},
  docs=["FM"], premise="识别到词典中已维护的药名", msg="{term}的给药途径“{value}”不在允许范围（{allowed}）", sug="更正给药途径（卡孕栓不得写“肠线”）", basis="勾选表 分娩单第1项")
R("R-FM-02", "诊断完整性提示", [19], {"type": "manual"}, docs=["FM"], tier="L3", premise="需要结合分娩情况判断",
  basis="勾选表 分娩单第3、4项", ai="根据分娩单内容，按“出生体重≥4000g须有巨大儿、总产程短须有急产、绕颈/球拍胎盘/胎窘/死胎须有诊断”等口径，提示诊断可能不完整之处，并引用原文依据；无法判断时如实说明。")
R("R-FM-03", "手术/操作名称完整", [21], {"type": "required_empty", "fields": ["operation_names"]},
  docs=["FM"], premise="分娩单有手术/操作记录区", msg="手术/操作名称为空：{fields}", sug="补全手术或操作名称（如会阴裂伤缝合术、清宫术）", basis="勾选表 分娩单第2项")
R("R-FM-04", "缩宫素/益母草用法", [27], {"type": "dictionary_match", "term_field": "drug_name", "value_field": "drug_route", "dict_type": "drug_route"},
  docs=["FM"], premise="识别到缩宫素或益母草", msg="{term}的给药途径“{value}”不在允许范围（{allowed}）", sug="补全或更正用法、途径、剂量", basis="历年汇总 查看重点 分娩单第4条")
R("R-FM-05", "产后2小时膀胱评估", [23], {"type": "required_empty", "fields": ["bladder_assessment_post2h"]},
  docs=["FM"], premise="产后 2 小时观察记录", msg="产后2小时膀胱评估为空：{fields}", sug="补记膀胱充盈度/是否排尿", basis="勾选表 分娩单第7项")
R("R-FM-06", "接生者、巡回者签名", [24], {"type": "region_presence", "field": "accoucheur_sign", "expect": "present"},
  docs=["FM"], premise="分娩单签名区", msg="第{row}行接生者签名为空", sug="补签接生者手写签名", basis="历年汇总 查看重点 分娩单第7条")
R("R-FM-07", "接生者与护婴者不得同一人", [24], {"type": "person_relation", "left": "accoucheur_sign", "right": "baby_nurse_sign", "relation": "different"},
  docs=["FM"], tier="L2", premise="接生者与护婴者均有签名", msg="接生者与护婴者签名图样相似度 {similarity}，疑似同一人", sug="接生与护婴不得为同一人，请核对", basis="勾选表 分娩单第8项")
R("R-FM-08", "“舌下”错写为“设下”", [26], {"type": "fulltext_search", "patterns": ["设下"], "must": "absent"},
  docs=["FM"], premise="全文检索", msg="发现错别字“{hit}”", sug="更正为“舌下”", basis="历年汇总 分娩单 错别字/备注错误")

# ---- 产程单 ----
R("R-CC-01", "先露位置/检查方式未写", [30], {"type": "required_empty", "fields": ["fetal_station", "exam_method"]},
  docs=["CC"], premise="每次查体记录逐行核对", msg="第{row}行查体记录缺少：{fields}", sug="补写先露位置和检查方式", basis="勾选表 产程单第2项")
R("R-CC-02", "转入产房时间", [40, 57], {"type": "required_empty", "fields": ["transfer_labor_room_time"]},
  docs=["CC", "DC"], premise="有转入产房记录区", msg="转入产房时间为空：{fields}", sug="补记转入产房时间", basis="勾选表 产程单第9项、待产单第3项")
R("R-CC-03", "膀胱/小便评估", [35, 46], {"type": "required_empty", "fields": ["bladder_assessment"]},
  docs=["CC", "CY"], premise="每次宫缩记录同步评估小便", msg="第{row}行未评估膀胱/小便：{fields}", sug="补记膀胱/小便评估；2小时未解须导尿并记录", basis="勾选表 产程单第5项、催产单第7项")
R("R-CC-04", "胎次完整", [33, 43], {"type": "required_empty", "fields": ["gravida_para"]},
  docs=["CC", "CY"], premise="表头胎次", msg="胎次为空：{fields}", sug="补写胎次", basis="勾选表 产程单第10项")
R("R-CC-05", "接手术室时间", [40, 57], {"type": "required_empty", "fields": ["to_or_time"]},
  docs=["CC", "DC"], req_profile=["surgery"], when={"surgery": True}, premise="有手术", msg="接手术室时间为空：{fields}", sug="补记接手术室时间", basis="勾选表 产程单第9项")
R("R-CC-06", "宫颈韧度/硬度记录", [31], {"type": "manual"}, docs=["CC"], tier="L3", premise="需结合产程阶段判断",
  basis="勾选表 产程单第3项", ai="核对产程单各阶段的宫颈韧度/硬度记录：宫口开大各阶段应有宫颈硬度记录，开全后仍记录韧度属于错误。请引用原文说明。")

# ---- 催产单 ----
R("R-CY-01", "停滴须写停止时间", [45], {"type": "required_when", "when_field": "oxytocin_status", "equals_any": ["停滴", "停"], "required_field": "stop_time"},
  docs=["CY"], premise="滴注状态为停滴", msg="第{row}行已“{when}”但未写停止时间", sug="补写停滴的停止时间", basis="历年汇总 查看重点 催产单第4条")
R("R-CY-02", "催产期间每2小时评估小便", [46], {"type": "frequency", "field": "voiding_time", "every_minutes": 120, "start_field": "oxytocin_start", "tolerance_minutes": 20},
  docs=["CY"], premise="催产全程", msg="每2小时小便评估缺少 {count} 个时点：{missing}", sug="补齐每2小时膀胱/小便评估", basis="勾选表 催产单第7项")

# ---- 新生儿单 ----
R("R-XSE-01", "Apgar评分齐全", [51], {"type": "required_empty", "fields": ["apgar1", "apgar5", "apgar10"]},
  docs=["XSE"], premise="模板要求适用", msg="Apgar评分缺少：{fields}", sug="补齐1、5、10分钟Apgar评分", basis="勾选表 新生儿单第1项")
R("R-XSE-02", "转科时间、原因、医嘱齐全", [50], {"type": "required_empty", "fields": ["transfer_time", "transfer_reason", "transfer_order"]},
  docs=["XSE"], req_profile=["newborn_transfer"], when={"newborn_transfer": True}, premise="新生儿转科", msg="转科记录缺少：{fields}", sug="转出时间、转科原因、转科医嘱须齐全一致", basis="勾选表 新生儿单第3项")

# ---- 待产单 ----
R("R-DC-01", "胎心时间间隔（默认阈值）", [56], {"type": "max_gap", "field": "fh_time", "threshold_minutes": 240},
  docs=["DC"], premise="待产时段内存在至少两条可信胎心记录，且没有可依据的医嘱频次",
  msg="相邻胎心记录间隔超过4小时：{prev_time} 至 {next_time}（{gap}）", sug="核对并补齐缺失的胎心记录", basis="历年汇总 查看重点 待产单第2条")
R("R-DC-02", "入院胎心未记录", [59], {"type": "required_empty", "fields": ["fh_admission"]},
  docs=["DC"], premise="入院即刻应记录一次胎心", msg="入院胎心为空：{fields}", sug="补记入院胎心", basis="勾选表 待产单第1项")
R("R-DC-03", "胎心记录符合医嘱频次", [56, 34, 48], {"type": "order_frequency", "order_term": "胎心监测", "record_field": "fh_time", "tolerance_minutes": 20},
  docs=["DC", "CC", "CY"], premise="医嘱单中有胎心监测医嘱且频次可解析", msg="胎心记录缺少 {count} 个时点：{missing}", sug="按医嘱频次补齐胎心记录", basis="历年汇总 查看重点 待产单/产程单/催产单")
R("R-DC-04", "基本信息完整", [62], {"type": "required_empty", "fields": ["edc", "gpa", "past_history", "allergy_history"]},
  docs=["DC"], premise="待产单表头", msg="基本信息缺少：{fields}", sug="补齐预产期、孕产史、既往史、过敏史", basis="勾选表 待产单第6项")

# ---- 核查单 ----
R("R-HC-01", "核查单应建已建", [70, 71], {"type": "document_presence", "expected": ["HC"], "when": {"delivery_mode": ["顺产", "顺转剖"]}, "item_names": {"HC": "核查单"}},
  req_profile=["delivery_mode"], premise="分娩方式为顺产或顺转剖", msg="应有文书缺失", basis="勾选表 核查单第1项")
R("R-HC-02", "核查单空项", [64], {"type": "required_empty", "fields": ["hc_header", "hc_labor", "hc_delivery", "hc_post2h", "hc_special"]},
  docs=["HC"], premise="表头、临产、接产、产后2小时、特殊情况五段", msg="核查单缺少内容：{fields}", sug="逐栏补齐，特殊情况无则注明“无”", basis="勾选表 核查单第2项")
R("R-HC-03", "只显示医师工号不显示姓名", [66], {"type": "expression", "expr": {"and": [{"not": {"missing": {"var": "doctor_no"}}}, {"missing": {"var": "doctor_name"}}]}},
  docs=["HC"], tier="L2", premise="有医师工号", msg="只显示医师工号，未显示医师姓名", sug="人工核对医师工号与姓名", basis="历年汇总 查看重点 核查单第4条")
R("R-HC-04", "医师签名", [66], {"type": "region_presence", "field": "doctor_sign", "expect": "present"},
  docs=["HC"], tier="L2", premise="医师签名区", msg="第{row}行医师签名为空", sug="请医生补签", basis="勾选表 核查单第4项")
R("R-HC-05", "操作者与清点者不是同一人", [72], {"type": "person_relation", "left": "operator_sign", "right": "counter_sign", "relation": "different"},
  docs=["HC"], tier="L2", premise="两处签名均存在", msg="操作者与清点者签名图样相似度 {similarity}，疑似同一人", sug="操作者与清点者不得为同一人，请核对", basis="勾选表 核查单第8项")

# ---- 护理单 ----
R("R-HL-01", "入院护理记录与出入量", [74], {"type": "fulltext_search", "patterns": ["护理记录", "出入量"], "must": "present"},
  docs=["HL"], premise="一般护理记录单全文", msg="未见“{hit}”", sug="补记入院一般护理记录和出入量", basis="勾选表 护理单第4项")

# ---- 体征单 ----
R("R-TZ-01", "tid血压时点漏记", [77], {"type": "frequency", "field": "bp_time", "per_day": 3, "start_field": "record_start", "end_field": "record_end"},
  docs=["TZ"], premise="没有医嘱频次可依据时，按每班三次核对", msg="血压记录缺少 {count} 个时段：{missing}", sug="补齐每班血压记录", basis="历年汇总 查看重点 体征单第2条")
R("R-TZ-02", "心电监护勾选", [79], {"type": "region_presence", "field": "ecg_monitor_check", "expect": "present"},
  docs=["TZ"], tier="L2", premise="有心电监护记录", msg="第{row}行未勾选“心电显示”", sug="核对医嘱后补勾", basis="勾选表 体征单第3项")
R("R-TZ-03", "血压记录符合医嘱频次", [77], {"type": "order_frequency", "order_term": "测血压", "record_field": "bp_time", "tolerance_minutes": 20},
  docs=["TZ"], premise="医嘱单中有测血压医嘱且频次可解析", msg="血压记录缺少 {count} 个时点：{missing}", sug="按医嘱频次补齐血压记录", basis="历年汇总 查看重点 体征单第2条")
R("R-TZ-04", "血氧漏记", [81], {"type": "required_empty", "fields": ["spo2"]},
  docs=["TZ"], premise="心电监测记录逐行核对", msg="第{row}行血氧饱和度为空：{fields}", sug="补记血氧饱和度", basis="勾选表 体征单第4项")
R("R-TZ-05", "固定时点漏记", [80], {"type": "frequency", "field": "vital_time", "anchor_times": ["00:00", "07:00", "15:00", "21:00"], "start_field": "record_start", "end_field": "record_end", "tolerance_minutes": 60},
  docs=["TZ"], premise="记录期内每个固定时点", msg="固定时点生命体征缺少 {count} 个：{missing}", sug="补齐0点、7点、15点、21点生命体征", basis="勾选表 体征单第6项")
R("R-TZ-06", "分娩后2小时生命体征", [83], {"type": "manual"}, docs=["TZ"], tier="L3", premise="需结合分娩时间判断",
  basis="勾选表 体征单第5项",
  ai="核对体征单：从分娩时间起 2 小时内是否有连续的生命体征记录（体温、脉搏、呼吸、血压），不能只到分娩即刻。请引用原文说明所依据的时间点；文书中找不到分娩时间或无法判断时如实说明。")

# ---- 血糖单 ----
R("R-XT-01", "血糖时点齐全", [85], {"type": "required_empty", "fields": ["glu_fasting", "glu_post_breakfast", "glu_post_lunch", "glu_post_dinner", "glu_bedtime"], "ignore_values": ["未进食"]},
  docs=["XT"], premise="监测期内逐日核对", msg="第{row}行血糖时点缺少：{fields}", sug="补齐各时点血糖；未进食也要记录说明", basis="勾选表 血糖单第1项")
R("R-XT-02", "血糖监测符合医嘱", [89], {"type": "order_frequency", "order_term": "血糖监测", "record_field": "glucose_time", "tolerance_minutes": 30},
  docs=["XT"], premise="医嘱单中有血糖监测医嘱且频次可解析", msg="血糖记录缺少 {count} 个时点：{missing}", sug="按医嘱频次测量并记录", basis="勾选表 血糖单第4项")

# ---- 病重单 ----
R("R-BZ-01", "下病重即刻生命体征与首次评估", [90], {"type": "required_empty", "fields": ["vs_T", "vs_P", "vs_R", "vs_Bp", "first_assessment"]},
  docs=["BZ"], req_profile=["critical"], when={"critical": True}, premise="下病重或转 ICU", msg="下病重即刻记录缺少：{fields}", sug="补齐下病重即刻生命体征与首次评估/小结", basis="勾选表 病重单第1项")
R("R-BZ-02", "每班接班评估", [91], {"type": "frequency", "field": "shift_assessment_time", "per_day": 3, "start_field": "critical_start", "end_field": "last_record_time"},
  docs=["BZ"], premise="病重期间每班（含夜班）应有接班评估", msg="接班评估缺少 {count} 个班次：{missing}", sug="补齐每班接班评估", basis="勾选表 病重单第2项")
R("R-BZ-03", "大便性状颜色", [94], {"type": "required_when", "when_field": "stool_amount", "when_nonempty": True, "required_field": "stool_character"},
  docs=["BZ"], premise="记录了大便量", msg="第{row}行记录了大便量但未写性状颜色", sug="补写大便性状、颜色", basis="勾选表 病重单第3项")
R("R-BZ-04", "小便性状颜色", [94], {"type": "required_when", "when_field": "urine_amount", "when_nonempty": True, "required_field": "urine_character"},
  docs=["BZ"], premise="记录了尿量", msg="第{row}行记录了尿量但未写性状颜色", sug="补写小便性状、颜色", basis="勾选表 病重单第3项")
R("R-BZ-05", "转产后应停止病重记录", [90], {"type": "time_order", "earlier": "last_record_time", "later": "postpartum_transfer_time"},
  docs=["BZ"], premise="有转产后时间", msg="转产后仍有病重护理记录（末次记录 {earlier}，晚于转出时间 {later}）", sug="转产后停止病重记录", basis="勾选表 病重单第6项")

# ---- 跨文书 ----
R("R-X-01", "破膜时间一致", [22, 36, 47], {"type": "cross_doc_equal", "field": "rom_time", "docs": ["DC", "CC", "CY", "FM"], "normalize": "datetime"},
  fam="cross", premise="同一事件的破膜时间在不同文书中均可识别", msg="{field}不一致：{values}", sug="核对各文书破膜时间并统一", basis="勾选表 分娩单第6项、产程单第6项、催产单第2项")
R("R-X-02", "预产期一致", [32, 42, 62], {"type": "cross_doc_equal", "field": "edc", "docs": ["CC", "CY", "DC"]},
  fam="cross", premise="预产期在至少两份文书中出现", msg="{field}不一致：{values}", sug="核对预产期并统一", basis="勾选表 产程单第1项、催产单第1项")
R("R-X-03", "分娩时间一致", [22, 68], {"type": "cross_doc_equal", "field": "delivery_time", "docs": ["FM", "XSE", "TW", "CC", "HC"], "normalize": "datetime"},
  fam="cross", premise="分娩时间在至少两份文书中出现", msg="{field}不一致：{values}", sug="核对分娩时间并统一", basis="历年汇总 查看重点 分娩单第5条")
R("R-X-04", "新生儿出生体重一致", [28, 53], {"type": "cross_doc_equal", "field": "birth_weight", "docs": ["FM", "XSE", "TW"], "normalize": "number"},
  fam="cross", premise="出生体重在至少两份文书中出现", msg="{field}不一致：{values}", sug="核对出生体重并统一", basis="勾选表 分娩单第9项、新生儿单第5项")
R("R-X-05", "新生儿转科时间一致", [6, 50], {"type": "cross_doc_equal", "field": "newborn_transfer_time", "docs": ["TW", "XSE", "YZ"], "normalize": "datetime"},
  fam="cross", premise="新生儿转科时间在至少两份文书中出现", msg="{field}不一致：{values}", sug="核对转科时间并统一", basis="勾选表 体温单第12项")
R("R-X-06", "规律宫缩/临产时间一致", [22, 68], {"type": "cross_doc_equal", "field": "labor_onset_time", "docs": ["HC", "FM", "CC"], "normalize": "datetime"},
  fam="cross", premise="规律宫缩（临产）时间在至少两份文书中出现", msg="{field}不一致：{values}", sug="核对规律宫缩时间并统一", basis="勾选表 核查单第3项")
R("R-X-07", "胎位一致", [33, 53], {"type": "cross_doc_equal", "field": "fetal_position", "docs": ["CC", "FM", "XSE"], "normalize": "text"},
  fam="cross", premise="胎位在至少两份文书中出现", msg="{field}不一致：{values}", sug="核对胎位并统一", basis="勾选表 产程单第10项")
R("R-X-08", "孕周/孕产次一致", [53], {"type": "cross_doc_equal", "field": "gestational_weeks", "docs": ["XSE", "FM", "DC"], "normalize": "text"},
  fam="cross", premise="孕周在至少两份文书中出现", msg="{field}不一致：{values}", sug="核对孕周并统一", basis="勾选表 新生儿单第5项")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    # 勾选表
    seq: dict[str, int] = {}
    items = []
    for doc, text, how_to, pts, rules in CHECK_ITEMS:
        seq[doc] = seq.get(doc, 0) + 1
        items.append({"id": f"{doc}-{seq[doc]:02d}", "doc_type_code": doc, "seq": seq[doc], "text": text, "how_to": how_to, "problem_types": pts, "rules": rules})
    assert len(items) == 94, f"勾选表应为 94 项，实际 {len(items)}"
    (OUT / "check_items.json").write_text(json.dumps({"pack_version": 1, "source": "产房护理文书现场抽查勾选表_A4.pdf", "note": "94 项现场抽查勾选表，按“查得到、可判定”压缩；rules 为覆盖该项的自动规则编号，为空表示仍需人工检查。", "check_items": items}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # 字段名称
    (OUT / "field_names.json").write_text(json.dumps({"pack_version": 1, "field_names": FIELD_NAMES}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # 词典
    dicts = [{**d, "enabled": 1, "confirmation_status": "待科室确认", "source": "历年汇总/现场抽查勾选表", "version": 1} for d in DICTIONARIES]
    (OUT / "dictionaries.json").write_text(json.dumps({"pack_version": 1, "note": "预置词典只收录历年汇总和勾选表中出现的词，其余由维护人员逐步添加。", "dictionaries": dicts}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # 规则：逐条用模型校验
    rule_nos = [r["rule_no"] for r in RULES]
    assert len(rule_nos) == len(set(rule_nos)), "规则编号重复"
    validated = [Rule.model_validate(r) for r in RULES]
    for it in items:
        missing = [x for x in it["rules"] if x not in rule_nos]
        assert not missing, f"勾选表 {it['id']} 引用了不存在的规则 {missing}"
    (OUT / "rules.json").write_text(
        json.dumps(
            {"pack_version": 1, "note": "规则台账第二层。全部为“待科室确认”；参数采用历年汇总的默认说法。", "rules": [r.model_dump(mode="json") for r in validated]},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    tiers = {t: sum(1 for r in validated if r.tier == t) for t in ("L1", "L2", "L3")}
    covered = {p for r in validated for p in r.problem_types}
    print(f"勾选表 {len(items)} 项；字段名称 {len(FIELD_NAMES)} 个；词典 {len(dicts)} 条；规则 {len(validated)} 条（L1={tiers['L1']} L2={tiers['L2']} L3={tiers['L3']}）；覆盖问题类型 {len(covered)}/94")
    return 0


if __name__ == "__main__":
    sys.exit(main())
