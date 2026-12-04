# 阶段二 · 知识图谱全量盘点（只读）

采集时间：2026-12-03T16:58:04　库：`ai0923`　来源：`Neo4jReadOnlyClient`（READ_ACCESS 会话）

## 0. 规模与零写入基线

| 项 | 前 | 后 | 一致 |
|---|---|---|---|
| 节点数 `MATCH (n) RETURN count(n)` | 44112 | 44112 | True |
| 关系数 `MATCH ()-[r]->() RETURN count(r)` | 274066 | 274066 | True |
| 标签数 `CALL db.labels()` | 7 | 7 | True |

## 2.1 标签清单

Cypher：`MATCH (n) RETURN labels(n) AS l, count(*) AS c ORDER BY c DESC`

| 标签 | 节点数 |
|---|---|
| Producer | 17201 |
| Disease | 8808 |
| Symptom | 5998 |
| Food | 4870 |
| Drug | 3828 |
| Check | 3353 |
| Department | 54 |

标签共 **7** 类；缺失标签：无；多标签节点组：无

## 2.2 关系清单（10 种必需关系）

Cypher：`MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS c`

| 关系 | 总数 | 起点→终点（计数） |
|---|---|---|
| `has_symptom` | 54717 | Disease→Symptom（54717） |
| `acompany_with` | 12029 | Disease→Disease（12029） |
| `command_drug` | 14649 | Disease→Drug（14649） |
| `recommand_drug` | 59467 | Disease→Drug（59467） |
| `do_eat` | 22238 | Disease→Food（22238） |
| `recommand_eat` | 40236 | Disease→Food（40236） |
| `no_eat` | 22247 | Disease→Food（22247） |
| `need_check` | 39425 | Disease→Check（39425） |
| `belongs_to` | 8807 | Disease→Department（8807） |
| `drugs_of` | 251 | Drug→Producer（251） |

库内全部关系类型 10 种；必需 10 种缺失：**无**；额外关系：{}

Cypher（方向）：`MATCH (a)-[r]->(b) RETURN labels(a), type(r), labels(b), count(*)`

## 2.3 Disease 属性非空率

Disease 节点总数 **8808**；属性键：cause, cure_department, cure_lasttime, cure_prob, cure_way, desc, easy_get, name, prevent

| 属性 | 非空率 | 非空 | 空串 | 占位符 | NULL | 基数 |
|---|---|---|---|---|---|---|
| `cause` | 99.81% | 8791 | 17 | 0 | 0 | 8708 |
| `cure_department` | 99.99% | 8807 | 1 | 0 | 0 | 49 |
| `cure_lasttime` | 99.86% | 8796 | 12 | 0 | 0 | 759 |
| `cure_prob` | 99.42% | 8757 | 51 | 0 | 0 | 919 |
| `cure_way` | 99.98% | 8806 | 2 | 0 | 0 | 961 |
| `desc` | 99.99% | 8807 | 1 | 0 | 0 | 8796 |
| `easy_get` | 99.94% | 8803 | 4 | 1 | 0 | 1321 |
| `name` | 100.00% | 8808 | 0 | 0 | 0 | 8807 |
| `prevent` | 99.58% | 8771 | 37 | 0 | 0 | 8103 |

期望属性缺失：无

## 2.4 名称抽样（每类 20 个，`ORDER BY rand()` 随机）

- **Disease**（20）：结核性中耳乳突炎、抽动秽语综合征、食管外压和牵拉、睾丸癌、查加斯病、变应性皮肤结节性血管炎、淀粉样变性周围神经病、幼年性黄色肉芽肿、鼻中隔偏曲、久疟、痰浊头痛、咽肌麻痹、小儿获得性免疫缺陷综合征肾病、小儿发烧、胸部丝虫病、卵巢交界性肿瘤、妊娠合并生殖道沙眼衣原体感染、老年人上消化道出血、急性海绵窦栓塞性静脉炎、小儿肠系膜淋巴结结核
- **Symptom**（20）：肝积水、声带肥厚、眼结膜水肿及角膜溃疡、右上腹痛、锁骨上的搏动性肿块、反复上呼吸道感染、血压偏低、核心抗体（抗H...、掌跖角化过度、肝结节、阴道不规则出血、TOM、纵隔淋巴结增生、指(趾)骨梗死、多形红斑样皮疹、耳鼓膜破裂、眶周瘀斑、头皮撕裂伤、湿罗音、臀沟展平和下垂
- **Drug**（20）：银杏叶提取物滴剂、灵仙跌打片、妇乐冲剂、创灼膏、阿奇霉素片、抗菌消炎胶囊、骨苓通痹丸、马来酸桂哌齐特注射液、碳酸钙片、降脂宁颗粒、利巴韦林胶囊、广东凉茶颗粒、注射用青霉素钾、氯雷他定片、来氟米特片、盐酸二甲双胍片、左羟丙哌嗪分散片、消渴灵片、盐酸洛贝林注射液、局方
- **Food**（20）：酱青萝卜丝、炝菜花、槟榔糯米粥、酱白菜、烧金针菇、酥炸菜花、核桃虾仁粥、芝麻扁豆、香蕉卷、荠菜冬笋、玉液煲鸡、人参香菇大补鸡、豆腐皮粥、老鸭绿豆汤、羊肉烩面、鲤鱼补血汤、莲子芡实荷叶粥、牛肉萝卜白米粥、山药茶、香炖羊肉
- **Check**（20）：白氨酸、血清α-羟丁酸脱氢酶（α-HBDH）、妇科的保健体检、钼靶摄影检查、X染色质、异形嗜中性粒细胞、血清乳酸脱氢酶同工酶（LDHI）、甲状旁腺激素（PTH）试验、直肠-肛门运动功能测定、伸肘试验、内镜下胆道减压、泪膜破裂时间、促肾上腺皮质激素（ACTH）兴奋试验、婴幼儿肌肉骨骼系统检查、胃液尿素测定、脑脊液的显微镜检查、肾脏超声检查、风疹病毒抗体IgG、男科计算器体层扫描 (CT)、伸踝试验
- **Department**（20）：遗传病科、儿科综合、男科、耳鼻喉科、小儿内科、心理科、产科、皮肤科、肿瘤内科、泌尿内科、肾内科、神经内科、生殖健康、急诊科、不孕不育、内分泌科、口腔科、泌尿外科、神经外科、感染科
- **Producer**（20）：九势生物制药氯化钠注射液、松鹿乌龙养血胶囊、人民药业抑亢丸、999感冒灵颗粒、辽宁奥达豆腐果苷片、山西振东泰盛注射用青霉素钠、德众、北京红林布洛芬缓释胶囊、江西制药氟哌啶醇片、吉林广春盐酸氨溴索葡萄糖注、白求恩医科胸腺肽注射液、吉林巨仁堂通窍鼻炎片、山西黄河麝香接骨胶囊、福建汇天磺胺嘧啶片、莱福隆、南国药业呋塞米注射液、亨瑞达制药利巴韦林含片、本色祛白酊、广州香雪硝苯地平片、迪赛生物复方甘草酸单铵注射

### 关键名称定位（2.4 专项）

Cypher：`MATCH (n) WHERE n.name IN $names RETURN n.name, labels(n), size([(n)--()|1])`

| 名称 | 所在标签 | 度数 |
|---|---|---|
| 发热 | **不存在** | 0 |
| 发烧 | Symptom | 178 |
| 感冒 | Disease | 56 |

补充：`MATCH (n) WHERE n.name CONTAINS '发烧'` 命中 6 条：发烧(Symptom)、小儿发烧(Disease)、持续发烧(Symptom)、小儿发烧后身上起红点(Symptom)、反复发烧(Symptom)、小儿长牙发烧(Symptom)

## 2.5 关系抽样（10 关系 × 5 组 = 50 组三元组）

| 关系 | 主体 | 客体 |
|---|---|---|
| `has_symptom` | 先天性肿瘤（Disease） | 视力障碍（Symptom） |
| `has_symptom` | 维生素B6依赖综合征（Disease） | 抑郁（Symptom） |
| `has_symptom` | 小儿血管瘤（Disease） | 耳鸣（Symptom） |
| `has_symptom` | 舌病（Disease） | 舌乳头消失（Symptom） |
| `has_symptom` | 肺炎链球菌败血症（Disease） | 昏迷（Symptom） |
| `acompany_with` | 脊柱骨折（Disease） | 褥疮（Disease） |
| `acompany_with` | 多发性脑膜瘤（Disease） | 脑水肿（Disease） |
| `acompany_with` | 湄公血吸虫病（Disease） | 休克（Disease） |
| `acompany_with` | 婴儿型黑矇性痴呆（Disease） | 共济失调（Disease） |
| `acompany_with` | 乙型肝炎病毒相关性肾炎（Disease） | 慢性肝炎（Disease） |
| `command_drug` | 光感型药疹（Disease） | 醋酸氟轻松乳膏（Drug） |
| `command_drug` | 中青年脑梗死（Disease） | 通脉颗粒（Drug） |
| `command_drug` | 老年人甲减性心脏病（Disease） | 左甲状腺素钠片（Drug） |
| `command_drug` | 小儿牙本质生长不全综合征（Disease） | 人工牛黄甲硝唑胶囊（Drug） |
| `command_drug` | 恶性胸腔积液（Disease） | 臌症丸（Drug） |
| `recommand_drug` | 怔忡（Disease） | 抗栓胶囊（Drug） |
| `recommand_drug` | 主动脉肠道瘘（Disease） | 盐酸丁卡因注射液（Drug） |
| `recommand_drug` | 跖趾关节痛（Disease） | 天麻胶囊（Drug） |
| `recommand_drug` | 脑干肿瘤（Disease） | 司莫司汀胶囊（Drug） |
| `recommand_drug` | 帽状腱膜下脓肿（Disease） | 盐酸米诺环素胶囊（Drug） |
| `do_eat` | 单纯疱疹病毒性角膜炎（Disease） | 鸡蛋黄（Food） |
| `do_eat` | 结膜充血（Disease） | 鸡心（Food） |
| `do_eat` | 急性肺炎（Disease） | 面条(干切面)（Food） |
| `do_eat` | 肉瘿（Disease） | 鸡肉（Food） |
| `do_eat` | 小儿肠吸收不良综合征（Disease） | 白扁豆（Food） |
| `recommand_eat` | 小儿病毒相关吞噬血细胞综合征（Disease） | 萝卜豆腐汤（Food） |
| `recommand_eat` | 老年大便失禁（Disease） | 补血益肠白瓜鱼尾汤（Food） |
| `recommand_eat` | 心房扑动与心房颤动（Disease） | 人参香菇大补鸡（Food） |
| `recommand_eat` | 主-肺动脉隔缺损（Disease） | 奶油扒白菜（Food） |
| `recommand_eat` | 症瘕（Disease） | 栗豆腐（Food） |
| `no_eat` | 跖骨骨折（Disease） | 鹅肉（Food） |
| `no_eat` | 不随意运动（Disease） | 啤酒（Food） |
| `no_eat` | 先天性副舟骨（Disease） | 红葡萄酒（Food） |
| `no_eat` | 乳腺纤维腺瘤（Disease） | 螃蟹（Food） |
| `no_eat` | 亚健康（Disease） | 白酒（Food） |
| `need_check` | 小儿梅克尔憩室（Disease） | 腹部平片（Check） |
| `need_check` | 甲型副伤寒（Disease） | 伤寒、副伤寒血清凝集试验（肥达氏试验,肥达反应,Widal）（Check） |
| `need_check` | 维生素C缺乏病（Disease） | 叶酸（Check） |
| `need_check` | 口腔灶性上皮增生（Disease） | 真菌组织病理学（Check） |
| `need_check` | 癌性神经肌病（Disease） | 神经系统检查（Check） |
| `belongs_to` | 小儿坏死性龈口炎（Disease） | 儿科综合（Department） |
| `belongs_to` | 外阴尤因肉瘤（Disease） | 妇科（Department） |
| `belongs_to` | 颈肩痛（Disease） | 骨外科（Department） |
| `belongs_to` | 其他沙门菌感染（Disease） | 消化内科（Department） |
| `belongs_to` | 网状青斑和青斑性血管炎（Disease） | 风湿免疫科（Department） |
| `drugs_of` | 垂盆草颗粒（Drug） | 垂盆草颗粒（Producer） |
| `drugs_of` | 樟脑磺酸钠注射液（Drug） | 樟脑磺酸钠注射液（Producer） |
| `drugs_of` | 中性胰岛素注射液（Drug） | 中性胰岛素注射液（Producer） |
| `drugs_of` | 富马酸亚铁片（Drug） | 富马酸亚铁片（Producer） |
| `drugs_of` | 灵仙跌打片（Drug） | 灵仙跌打片（Producer） |

## 2.6 数据质量

| 标签 | 空/NULL 名 | 占位符名 | 重名组 | 单字名 | 孤立节点 |
|---|---|---|---|---|---|
| Disease | 0 | 0 | 1 | 7 | 1 |
| Symptom | 0 | 0 | 0 | 1 | 0 |
| Drug | 0 | 0 | 0 | 3 | 0 |
| Food | 0 | 0 | 0 | 5 | 0 |
| Check | 0 | 0 | 0 | 2 | 0 |
| Department | 0 | 0 | 0 | 0 | 6 |
| Producer | 0 | 0 | 0 | 0 | 16950 |

重名样例：{"Disease": [{"name": "胎膜早破", "c": 2}]}

## 附：查询清单（可复查）

| # | 查询 | 返回行数 | 耗时(ms) |
|---|---|---|---|
| 1 | 2.1a 标签清单（原始 labels(n)） | 7 | 54.8 |
| 2 | 2.1b 标签粒度计数（UNWIND labels） | 7 | 45.9 |
| 3 | 2.2a 关系类型清单 | 10 | 230.0 |
| 4 | 2.2b 关系方向统计（起点标签→终点标签） | 10 | 448.3 |
| 5 | 2.3a Disease 属性键清单 | 9 | 54.9 |
| 6 | 2.3b Disease 节点总数 | 1 | 5.4 |
| 7 | 2.3c 属性非空率 cause | 1 | 269.2 |
| 8 | 2.3d 属性抽样 cause | 3 | 37.8 |
| 9 | 2.3e 属性基数 cause | 1 | 108.8 |
| 10 | 2.3c 属性非空率 cure_department | 1 | 56.8 |
| 11 | 2.3d 属性抽样 cure_department | 3 | 43.5 |
| 12 | 2.3e 属性基数 cure_department | 1 | 28.6 |
| 13 | 2.3c 属性非空率 cure_lasttime | 1 | 51.9 |
| 14 | 2.3d 属性抽样 cure_lasttime | 3 | 35.1 |
| 15 | 2.3e 属性基数 cure_lasttime | 1 | 20.2 |
| 16 | 2.3c 属性非空率 cure_prob | 1 | 48.2 |
| 17 | 2.3d 属性抽样 cure_prob | 3 | 35.6 |
| 18 | 2.3e 属性基数 cure_prob | 1 | 28.2 |
| 19 | 2.3c 属性非空率 cure_way | 1 | 112.6 |
| 20 | 2.3d 属性抽样 cure_way | 3 | 40.9 |
| 21 | 2.3e 属性基数 cure_way | 1 | 35.1 |
| 22 | 2.3c 属性非空率 desc | 1 | 103.9 |
| 23 | 2.3d 属性抽样 desc | 3 | 36.5 |
| 24 | 2.3e 属性基数 desc | 1 | 44.5 |
| 25 | 2.3c 属性非空率 easy_get | 1 | 52.6 |
| 26 | 2.3d 属性抽样 easy_get | 3 | 30.8 |
| 27 | 2.3e 属性基数 easy_get | 1 | 21.1 |
| 28 | 2.3c 属性非空率 name | 1 | 51.8 |
| 29 | 2.3d 属性抽样 name | 3 | 28.0 |
| 30 | 2.3e 属性基数 name | 1 | 29.4 |
| 31 | 2.3c 属性非空率 prevent | 1 | 184.0 |
| 32 | 2.3d 属性抽样 prevent | 3 | 50.6 |
| 33 | 2.3e 属性基数 prevent | 1 | 66.9 |
| 34 | 2.4 名称抽样 Disease | 20 | 28.6 |
| 35 | 2.4 名称抽样 Symptom | 20 | 17.6 |
| 36 | 2.4 名称抽样 Drug | 20 | 13.8 |
| 37 | 2.4 名称抽样 Food | 20 | 14.3 |
| 38 | 2.4 名称抽样 Check | 20 | 12.4 |
| 39 | 2.4 名称抽样 Department | 20 | 6.6 |
| 40 | 2.4 名称抽样 Producer | 20 | 41.6 |
| 41 | 2.4b 关键名称定位 | 2 | 73.3 |
| 42 | 2.4c 关键名称模糊定位（CONTAINS） | 6 | 69.2 |
| 43 | 2.5 三元组抽样 has_symptom | 5 | 398.8 |
| 44 | 2.5 三元组抽样 acompany_with | 5 | 302.8 |
| 45 | 2.5 三元组抽样 command_drug | 5 | 214.7 |
| 46 | 2.5 三元组抽样 recommand_drug | 5 | 353.1 |
| 47 | 2.5 三元组抽样 do_eat | 5 | 241.2 |
| 48 | 2.5 三元组抽样 recommand_eat | 5 | 319.9 |
| 49 | 2.5 三元组抽样 no_eat | 5 | 245.6 |
| 50 | 2.5 三元组抽样 need_check | 5 | 342.0 |
| 51 | 2.5 三元组抽样 belongs_to | 5 | 178.8 |
| 52 | 2.5 三元组抽样 drugs_of | 5 | 119.1 |
| 53 | 2.6a 空名节点 Disease | 1 | 128.8 |
| 54 | 2.6a 空名节点 Symptom | 1 | 96.9 |
| 55 | 2.6a 空名节点 Drug | 1 | 85.9 |
| 56 | 2.6a 空名节点 Food | 1 | 100.8 |
| 57 | 2.6a 空名节点 Check | 1 | 95.9 |
| 58 | 2.6a 空名节点 Department | 1 | 88.3 |
| 59 | 2.6a 空名节点 Producer | 1 | 123.1 |
| 60 | 2.6b 占位符名 Disease | 1 | 98.5 |
| 61 | 2.6b 占位符名 Symptom | 1 | 81.6 |
| 62 | 2.6b 占位符名 Drug | 1 | 73.3 |
| 63 | 2.6b 占位符名 Food | 1 | 75.9 |
| 64 | 2.6b 占位符名 Check | 1 | 72.1 |
| 65 | 2.6b 占位符名 Department | 1 | 67.9 |
| 66 | 2.6b 占位符名 Producer | 1 | 112.4 |
| 67 | 2.6c 重名节点 Disease | 1 | 194.2 |
| 68 | 2.6d 重名总数 Disease | 1 | 158.6 |
| 69 | 2.6c 重名节点 Symptom | 0 | 112.8 |
| 70 | 2.6d 重名总数 Symptom | 1 | 96.1 |
| 71 | 2.6c 重名节点 Drug | 0 | 100.2 |
| 72 | 2.6d 重名总数 Drug | 1 | 93.8 |
| 73 | 2.6c 重名节点 Food | 0 | 98.7 |
| 74 | 2.6d 重名总数 Food | 1 | 99.3 |
| 75 | 2.6c 重名节点 Check | 0 | 92.0 |
| 76 | 2.6d 重名总数 Check | 1 | 88.0 |
| 77 | 2.6c 重名节点 Department | 0 | 93.3 |
| 78 | 2.6d 重名总数 Department | 1 | 88.1 |
| 79 | 2.6c 重名节点 Producer | 0 | 150.9 |
| 80 | 2.6d 重名总数 Producer | 1 | 138.9 |
| 81 | 2.6e 单字名称 Disease | 1 | 90.6 |
| 82 | 2.6f 单字名称抽样 Disease | 7 | 94.0 |
| 83 | 2.6e 单字名称 Symptom | 1 | 66.6 |
| 84 | 2.6f 单字名称抽样 Symptom | 1 | 81.1 |
| 85 | 2.6e 单字名称 Drug | 1 | 66.7 |
| 86 | 2.6f 单字名称抽样 Drug | 3 | 72.7 |
| 87 | 2.6e 单字名称 Food | 1 | 86.9 |
| 88 | 2.6f 单字名称抽样 Food | 5 | 84.0 |
| 89 | 2.6e 单字名称 Check | 1 | 70.1 |
| 90 | 2.6f 单字名称抽样 Check | 2 | 86.7 |
| 91 | 2.6e 单字名称 Department | 1 | 82.9 |
| 92 | 2.6f 单字名称抽样 Department | 0 | 74.1 |
| 93 | 2.6e 单字名称 Producer | 1 | 100.2 |
| 94 | 2.6f 单字名称抽样 Producer | 0 | 108.2 |
| 95 | 2.6g 孤立节点 Disease | 1 | 175.9 |
| 96 | 2.6g 孤立节点 Symptom | 1 | 116.4 |
| 97 | 2.6g 孤立节点 Drug | 1 | 156.6 |
| 98 | 2.6g 孤立节点 Food | 1 | 99.1 |
| 99 | 2.6g 孤立节点 Check | 1 | 68.6 |
| 100 | 2.6g 孤立节点 Department | 1 | 71.4 |
| 101 | 2.6g 孤立节点 Producer | 1 | 89.6 |

完整 Cypher / 参数 / 抽样行见 `audit/out/graph_inventory.json` 的 `queries` 字段。
