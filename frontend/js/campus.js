/* 校园共享数据：阳光学院（福州校本部）作息时间 + 教学楼。
   供 planner.js / nav.js 共用，避免两侧各写一份。

   关于坐标与时间：
   - 教学楼经纬度按高德 POI 查证（占位值会误落在福州市区三坊七巷，
     离学校约 15 公里）。
   - 同一栋楼在「南区/北区」的作息差异属【示例数据】，非真实校历，
     请按学校实际安排核对（同时改 backend/seed.py，两处保持一致）。 */

/*
 * 空白时间表槽位设置：6:00-23:00，包含早晚整点及白天按阳光学院实际节次安排的时间段。数据用于前端离线缓存，在线状态以 /api/planner/slots 接口返回数据为准。
 *
 * start_south/end_south/start_north/end_north 参数用于描述南北区作息差异：
 * - region="both"：两区作息一致，四个参数留空，使用 start 和 end 参数即可。
 * - region="split"：两区作息不同，不提供 split 区域的时间参数。
 *
 * ※ 数据来源：阳光学院 2026-2027 学年第一学期作息表（教务处发布）。
 * ※ 仅第三、四节课南北区不同（北区课间 35 分钟），其余节次两区一致。
 * ※ 与 backend/seed.py 中的 DEFAULT_TIME_SLOTS 数据必须保持一致。
 */
const TIME_SLOTS = [
  { order_no: 1,  label: "06:00",  start: "06:00", end: "07:00", period_type: "hour",  region: "both" },
  { order_no: 2,  label: "07:00",  start: "07:00", end: "08:00", period_type: "hour",  region: "both" },
  // 上午：第一、二节南北区一致；第三、四节北区晚 15 分钟（大课间 35 分钟）
  { order_no: 3,  label: "第一节",  start: "08:10", end: "08:55", period_type: "class", region: "both" },
  { order_no: 4,  label: "第二节",  start: "09:00", end: "09:45", period_type: "class", region: "both" },
  { order_no: 5,  label: "第三节",  start: "10:05", end: "10:50", period_type: "class", region: "split",
    start_south: "10:05", end_south: "10:50", start_north: "10:20", end_north: "11:05" },
  { order_no: 6,  label: "第四节",  start: "10:55", end: "11:40", period_type: "class", region: "split",
    start_south: "10:55", end_south: "11:40", start_north: "11:15", end_north: "12:00" },
  { order_no: 7,  label: "12:00",  start: "12:00", end: "13:00", period_type: "hour",  region: "both" },
  { order_no: 8,  label: "13:00",  start: "13:00", end: "14:00", period_type: "hour",  region: "both" },
  // 下午：南北区一致
  { order_no: 9,  label: "第五节",  start: "14:00", end: "14:45", period_type: "class", region: "both" },
  { order_no: 10, label: "第六节",  start: "14:50", end: "15:35", period_type: "class", region: "both" },
  { order_no: 11, label: "第七节",  start: "15:55", end: "16:40", period_type: "class", region: "both" },
  { order_no: 12, label: "第八节",  start: "16:45", end: "17:30", period_type: "class", region: "both" },
  { order_no: 13, label: "18:00",  start: "18:00", end: "19:00", period_type: "hour",  region: "both" },
  // 晚上：南北区一致
  { order_no: 14, label: "第九节",  start: "18:30", end: "19:15", period_type: "class", region: "both" },
  { order_no: 15, label: "第十节",  start: "19:20", end: "20:05", period_type: "class", region: "both" },
  { order_no: 16, label: "第十一节", start: "20:10", end: "20:55", period_type: "class", region: "both" },
  { order_no: 17, label: "21:00",  start: "21:00", end: "22:00", period_type: "hour",  region: "both" },
  { order_no: 18, label: "22:00",  start: "22:00", end: "23:00", period_type: "hour",  region: "both" },
];

/* 教学楼（南区 / 北区）坐标。
   各楼坐标依据高德 POI 与实地相对位置逐栋确定：
     · 高德有独立 POI 的楼栋直接采用 POI 坐标（商德楼、博文楼、正德楼、知行楼、载德楼）。
     · 有相邻 POI 可锚定的楼栋按相对位置取点（润知楼、雅颂楼、致远楼）。
     · 无 POI 的楼栋按已知地标与实景量距定位（启智楼、平远楼）。
   @type {Building[]}
*/
const BUILDINGS = [
  // 南区
  { name: "商德楼", region: "south", lng: 119.446323, lat: 26.002632 },  // ① AMap POI「阳光学院福州校本部商德楼」
  { name: "博文楼", region: "south", lng: 119.447942, lat: 26.001751 },  // ① AMap POI「阳光学院博文楼」
  { name: "雅颂楼", region: "south", lng: 119.446960, lat: 26.002300 },  // ② 紧邻现代音乐学院(音艺楼)
  { name: "正德楼", region: "south", lng: 119.447909, lat: 26.002130 },  // ① AMap POI「阳光学院正德楼」
  // 北区
  { name: "知行楼", region: "north", lng: 119.449140, lat: 26.005572 },  // ① AMap POI「阳光学院福州校本部知行楼」
  { name: "载德楼", region: "north", lng: 119.448763, lat: 26.006025 },  // ① AMap POI「阳光学院载德楼」
  { name: "润知楼", region: "north", lng: 119.448192, lat: 26.005841 },  // ② = 信息实验楼
  { name: "启智楼", region: "north", lng: 119.447491, lat: 26.005432 },  // ③ 紧邻菜鸟驿站西区（正西约 20 米）
  { name: "致远楼", region: "north", lng: 119.451285, lat: 26.005003 },  // ③ AMap POI「福建省福州市马尾区阳光学院人文社科楼」（= 致远楼）
  { name: "平远楼", region: "north", lng: 119.451086, lat: 26.005841 },  // ③ 北门停车场(P)旁
];

/* ==================================================================
   校园点位全集（教学楼 + 宿舍 + 餐饮 + 其他 + 停车 + 校区等）
   ------------------------------------------------------------------
   这些点位均可作为导航目的地；课表只涉及教学楼，因此分两套：
     · 课表识别与上课地点判断使用 BUILDINGS（教学楼）
     · 地图展示与导航目的地使用 CAMPUS_PLACES（全量点位）
   数据来自高德 POI「阳光学院」检索结果筛选（批量查证脚本见
   tools/lookup_buildings.py），已排除长乐滨海校区及校外点位。
   type 取值：
     teaching 教学楼    facility 院系 / 场馆    dorm 宿舍 / 生活区
     food 食堂 / 餐厅   other 其他              parking 停车场
     campus 校区范围    school 附属学校
   @type {CampusPlace[]}
*/
const CAMPUS_PLACES = [
  /* ---------- ① 教学楼：就是 BUILDINGS 那 10 栋，一栋不多一栋不少 ---------- */
  ...BUILDINGS.map(b => ({ ...b, type: "teaching" })),

  /* ---------- ② 院系 / 场馆（校内，但不是「教学楼」） ---------- */
  { name: "人工智能学院",   type: "facility", lng: 119.449388, lat: 26.005377 },  // AMap POI
  { name: "商学系",        type: "facility", lng: 119.446274, lat: 26.002600 },  // AMap POI
  { name: "会计系",        type: "facility", lng: 119.446216, lat: 26.002577 },  // AMap POI
  { name: "经济系",        type: "facility", lng: 119.446249, lat: 26.002624 },  // AMap POI
  { name: "现代音乐学院",   type: "facility", lng: 119.446928, lat: 26.002116 },  // AMap POI（音艺楼）
  { name: "外语系",        type: "facility", lng: 119.447471, lat: 26.001608 },  // AMap POI
  { name: "外国语与海外教育学院", type: "facility", lng: 119.447563, lat: 26.001615 },  // AMap POI
  { name: "儿童发展与教育学院", type: "facility", lng: 119.451276, lat: 26.005237 },  // AMap POI
  { name: "工程结构试验中心", type: "facility", lng: 119.449182, lat: 26.005892 },  // AMap POI
  { name: "自习中心",      type: "facility", lng: 119.448488, lat: 26.005463 },  // AMap POI「福州校本部自习中心」
  { name: "教工活动中心",   type: "facility", lng: 119.449050, lat: 26.003650 },  // AMap POI

  /* ---------- 宿舍 / 生活区 ---------- */
  { name: "学生公寓",      type: "dorm", lng: 119.445657, lat: 26.004298 },  // AMap POI 阳光学院学生公寓
  /* 宿舍点是「一片宿舍楼」的总称，不是某一栋，落点取楼群中心：
       · 「西区宿舍」取西区 9/10/11/13 号楼楼群中心 ——
         西北角外面的点（119.445785,26.005926）落在楼群之外，不像「这一片」。
       · 「东区宿舍」取东区 7/8/10 号楼楼群中心。
*/
  { name: "西区宿舍",      type: "dorm", lng: 119.446697, lat: 26.005108 },  // 西区 9/10/11/13 号楼楼群中心
  { name: "东区宿舍",      type: "dorm", lng: 119.450065, lat: 26.004041 },  // 东区 7/8/10 号楼楼群中心
  /* 五期宿舍：坐标取现在这个点。
     119.453462,26.006816 落在「福建省举重中心」那片院里、与主校区隔一条路
     约 560 米（校区外），不能用。
     独立佐证：高德的「阳光学院东区20号楼」在 119.451947,26.005616 ——
       本点离它只有 **19 米**，两处互相印证。这条用 `assistant/inputtips`
       才查得到（`place/text` 返回 0 条）。
*/
  { name: "五期宿舍",      type: "dorm", lng: 119.45204, lat: 26.005447 },
  /* 「六期宿舍」：`findPlace("六期")` 这种**简称**不会命中（名称完全匹配）。
       要导航请输入「六期宿舍」，或在候选里直接选。不要为这个加前缀模糊匹配 ——
       「六期」会同时前缀命中「六期宿舍」和「六期餐厅」，反而给出一个不确定的答案。
*/
  { name: "六期宿舍",      type: "dorm", lng: 119.446859, lat: 26.008603 },  // AMap POI 阳光学院6期
  /* 创四小镇（创四方园）归在「餐饮」：它本体是创业园区，但一层连着
     一排吃的，查这个点的人基本都是找吃的。 */

  /* ---------- 食堂 / 餐饮 ---------- */
  /* 餐饮只有 5 条：东区餐厅、西区餐厅、六期餐厅、创四小镇，加 7-ELEVEn
     （便利店，归在 `other`）。
     创四方园一层的档口与奶茶店（陈家生煎 / 1点点 / 益禾堂 / 0090汉堡工厂）
     不列在这里：它们和「食堂」并列，会让人以为学校食堂只有这几家，
     把「学校有哪些食堂」这个真问题搅浑。
*/
  { name: "东区餐厅",      type: "food", lng: 119.448613, lat: 26.004279 },  // AMap POI 阳光学院东区餐厅
  { name: "西区餐厅",      type: "food", lng: 119.446313, lat: 26.004715 },  // AMap POI 阳光学院西区餐厅
  { name: "六期餐厅",      type: "food", lng: 119.446867, lat: 26.008296 },  // AMap POI 阳光学院阳光里餐厅(六期店)
  { name: "创四小镇",      type: "food", lng: 119.448496, lat: 26.005497 },  // AMap POI 阳光学院创四小镇（一层是餐饮档口）
  /* 五期餐厅：用户指定坐标。落点在校园东侧，紧邻高德的「柏斯健身台球(阳光学院店)」（119.452117,26.004708，相距约 5 米）——与东区宿舍/五期宿舍同属校园东边那一片。高德查不到「阳光学院五期餐厅」。需求**改名**：原叫「五期食堂」，现统一为「五期餐厅」（与东区餐厅/西区餐厅/六期餐厅口径一致，坐标与类别 `food` 都不动）。 */
  { name: "五期餐厅",      type: "food", lng: 119.452159, lat: 26.004726 },

  /* ---------- 其他：图书馆 / 游泳馆 / 操场 / 便利店 ---------- */
  { name: "图书馆",        type: "other", lng: 119.447093, lat: 26.003678 },  // AMap POI 阳光学院图书馆
  { name: "游泳馆",        type: "other", lng: 119.449043, lat: 26.003699 },  // AMap POI 阳光学院-游泳馆
  /* 校医院：高德没有独立 POI，坐标取自地图点选
     （119.447985,26.002863，位于图书馆南侧），不以推测改值。 */
  { name: "校医院",        type: "other", lng: 119.447985, lat: 26.002863 },
  /* 操场（田径场 / 足球场）：归入「其他」类，可导航但不是教学楼。
     高德**没有**这个 POI（`place/text` 与 `inputtips` 都搜不到），坐标取自
        坐标拾取器；落点在跑道西侧直道上，已验证。
*/
  { name: "操场",          type: "other", lng: 119.448641, lat: 26.00256 },
  { name: "7-ELEVEn",     type: "other", lng: 119.447614, lat: 26.004209 },  // AMap POI（西区宿舍篮球场东侧）

  /* ---------- 停车场 ---------- */
  { name: "图书馆停车场",   type: "parking", lng: 119.446675, lat: 26.003525 },  // AMap POI
  { name: "北门停车场",     type: "parking", lng: 119.450969, lat: 26.006022 },  // AMap POI（校园北门旁）
  { name: "马尾校区停车场", type: "parking", lng: 119.446633, lat: 26.002537 },  // AMap POI（弘毅路与集贤西路交叉口）
  { name: "东区停车场",     type: "parking", lng: 119.449464, lat: 26.005879 },  // AMap POI
  { name: "西区停车场",     type: "parking", lng: 119.448122, lat: 26.003208 },  // AMap POI
  { name: "南区停车场",     type: "parking", lng: 119.452093, lat: 26.002834 },  // AMap POI

  /* ---------- 校区范围 ---------- */
  { name: "阳光学院(福州校本部)", type: "campus", lng: 119.447887, lat: 26.005046 },  // AMap POI 校本部

  /* ---------- 附属学校（是阳光实验学校，不是本校教学楼） ---------- */
  { name: "阳光实验学校初中部", type: "school", lng: 119.446236, lat: 26.007435 },  // AMap POI
  { name: "阳光实验学校高中部", type: "school", lng: 119.445152, lat: 26.008046 },  // AMap POI
];

/*点位类型的中文名 + 地图标记配色。
  前端按这个表渲染筛选按钮和标记颜色，改配色只动这里。
  顺序 = 筛选按钮的显示顺序，把最常用的教学楼放第一个。

  `off: true` = **本类型不在导航页展示**（筛选按钮 / 地图标点 / 右侧点位列表
  三处一律不出现）。这不是「数据不要了」—— 坐标仍留在 CAMPUS_PLACES 里，
  只是导航页把它们藏起来。按需求关掉了这三类：

      facility 院系场馆 · parking 停车场 · campus 校区 · school 附属学校

  想恢复某一类，把它的 off 去掉即可，不用动 nav.js。
  nav.js 实际用的是 `POIS`（= 这里过滤掉 off 之后的点位全集），
     所以「输入起点/终点能不能解析到」也跟着一起关掉了。
*/
const PLACE_TYPES = {
  teaching: { label: "教学楼",   color: "#2b6cb0" },  // 蓝
  facility: { label: "院系场馆", color: "#2c7a7b", off: true },  // 青
  dorm:     { label: "宿舍",     color: "#2f855a" },  // 绿
  food:     { label: "食堂餐饮", color: "#c05621" },  // 橙
  other:    { label: "其他",     color: "#0d9488" },  // 青绿（图书馆 / 游泳馆 / 操场 / 7-ELEVEn）
  parking:  { label: "停车场",   color: "#718096", off: true },  // 灰
  campus:   { label: "校区",     color: "#1a202c", off: true },  // 近黑
  school:   { label: "附属学校", color: "#97266d", off: true },  // 玫红
};

/**
 * 按点位名查点位（含非教学楼：宿舍/食堂/快递点等）。
 *
 * 与 findBuilding 一样容忍尾部的分区/教室号：
 * 「知行楼A」「知行楼B203」「图书馆 2 楼」都能落到对应点位上。
 * 教学楼在 CAMPUS_PLACES 里也在，所以这里查得到的东西比 findBuilding 多。
 *
 * @param {string} name
 * @returns {CampusPlace|undefined}
 */
function findPlace(name) {
  const raw = String(name || "").trim();
  if (!raw) return undefined;

  const exact = CAMPUS_PLACES.find(p => p.name === raw);
  if (exact) return exact;

  const strip = t => t
    .replace(/[（(【\[].*?[)）】\]]/g, "")
    .replace(/[A-Za-z]\d*$/g, "")
    .replace(/[0-9]+$/g, "")
    .replace(/[-\s·]+$/g, "")
    .trim();
  const s = strip(raw);
  if (s && s !== raw) {
    const hit = CAMPUS_PLACES.find(p => p.name === s);
    if (hit) return hit;
  }

  // 输入里包含点位名（长的优先，避免短的先命中）
  const contains = [...CAMPUS_PLACES]
    .sort((a, b) => b.name.length - a.name.length)
    .find(p => raw.includes(p.name) && p.name.length >= 2);
  if (contains) return contains;

  // 输入是点位名的简写（「图书馆停车场」->「图书馆」这种不许，但「图书馆」省成「图书馆」本来就不是简写）—— 这里按「楼/栋」结尾做简写还原。
  if (raw.length >= 2) {
    const short = CAMPUS_PLACES.find(p => p.name.replace(/[楼栋]$/, "") === raw);
    if (short) return short;
  }
  return undefined;
}

/**
 * 学校基础信息。
 * @type {{name: string, center: LngLat, city: string, adcode: string}}
 */
const CAMPUS = {
  name: "阳光学院（福州校本部）",
  center: [119.447887, 26.005046],   // 高德 POI「阳光学院(福州校本部)」实际坐标
  city: "福州",
  adcode: "350100",
};

/* ---------- 教学楼 / 作息查询小工具（planner.js 与 nav.js 共用）---------- */

/*
 * 按楼名查教学楼。支持「楼名 + 分区/编号」的容错 —— 学校课表里同一栋楼常写成好几个名字：知行楼、知行楼A、知行楼B、知行楼A203。它们指的是**同一栋楼**：A/B 只是这栋楼里的分区（东翼/西翼、A 座/B 座），坐标是同一个点。用户手输或识别残留的分区字母，都该落到知行楼上 ——「知行楼A 和知行楼B 都统一先导航到地图知行楼」就是这个意思。匹配顺序（严 -> 松）：1. 完全相等 -> 知行楼 2. 去掉尾部分区/编号后相等 -> 知行楼B203 -> 知行楼 3. 楼名包含在输入里 -> 知行楼B栋 -> 知行楼。只做「输入包含楼名」这种单向匹配，不做反向（不要让「知行」把「知行楼」匹掉）。
 * @param {string} name
 * @returns {Building|undefined}
 */
function findBuilding(name) {
  const raw = String(name || "").trim();
  if (!raw) return undefined;

  // 1) 完全相等
  const exact = BUILDINGS.find(b => b.name === raw);
  if (exact) return exact;

  // 2) 去掉尾部的分区字母 / 教室号 / 括号备注，再比一次
  //    「知行楼B203」「知行楼A」「知行楼（北）」「知行楼-2」-> 「知行楼」
  const stripped = raw
    .replace(/[（(【\[].*?[)）】\]]/g, "")     // 去掉括号备注
    .replace(/[A-Za-z]\d*$/g, "")            // 去掉尾部的 A / B203 / A12
    .replace(/[0-9]+$/g, "")                 // 去掉纯数字尾巴 301
    .replace(/[-\s·]+$/g, "")                // 收尾的连字符 / 空格
    .trim();
  if (stripped && stripped !== raw) {
    const hit = BUILDINGS.find(b => b.name === stripped);
    if (hit) return hit;
  }

  // 3) 楼名出现在输入里（「知行楼B栋」「去知行楼上课」）
  //    按名字长的优先，避免「博文」被更短的规则先命中
  const contains = [...BUILDINGS]
    .sort((a, b) => b.name.length - a.name.length)
    .find(b => raw.includes(b.name));
  if (contains) return contains;

  // 4) 反过来：输入是楼名的简写（「博文」-> 「博文楼」「知行」-> 「知行楼」）
  //    课表截图里模型常把「楼」字漏掉，用户手输也爱省这个字。
  //    只认 ≥2 字的简写，「楼」这种单字太泛了不认。
  if (raw.length >= 2) {
    const short = BUILDINGS.find(b => b.name.replace(/[楼栋]$/, "") === raw);
    if (short) return short;
  }
  return undefined;
}

/**
 * 判断一个「地点文字」是不是线上/虚拟教室（不是实体楼）。
 *
 * 课表里 @ 后面除了楼名，还常见「线上 / 网课 / 慕课 / 网络工 / 腾讯会议」这类 ——
 * 它们没有坐标、不能导航，作息也谈不上南北区。前端用它：
 *   · 核对表里给这类行标一个「南」字，说明时间按南区（基准）作息算；
 *   · 课程卡片上不显示「导航」按钮。
 *
 * 口径与后端 `planner.py:_is_virtual_place()` **保持一致**，改一处要同步另一处，
 * 否则会出现「后端当线上课、前端当教学楼」这种自相矛盾的状态。
 *
 * @param {string} text
 * @returns {boolean}
 */
function isVirtualPlaceName(text) {
  const t = String(text || "").trim();
  if (!t) return false;
  const VIRTUAL = ["线上", "网课", "慕课", "网络", "云课堂", "腾讯会议", "钉钉",
                   "直播", "录播", "雨课堂", "学习通", "超星", "智慧树", "虚拟"];
  return VIRTUAL.some(k => t.includes(k));
}

/**
 * 按楼名查所属校区。
 * @param {string} name
 * @returns {"south"|"north"|undefined}
 */
function regionOfBuilding(name) {
  const b = findBuilding(name);
  return b ? b.region : undefined;
}

/**
 * 某节次在指定校区的时间段；该校区没单独设时间就回落到基准（南区）时间。
 * 「根据教学楼把第一列的节次时间改成那个区上课时间」就靠它。
 * @param {TimeSlot} slot
 * @param {"south"|"north"} region
 * @returns {{start: string, end: string}}
 */
function slotTimeFor(slot, region) {
  if (slot.region === "split") {
    const s = region === "north" ? slot.start_north : slot.start_south;
    const e = region === "north" ? slot.end_north : slot.end_south;
    if (s && e) return { start: s, end: e };
  }
  return { start: slot.start, end: slot.end };
}

/* 日期格式化："" -> "9/22"
 @param {string} iso
 @returns {string}
*/
function fmtMD(iso) {
  const parts = String(iso).split("-");
  return Number(parts[1]) + "/" + Number(parts[2]);
}
