"""
课表 Excel（.xls / .xlsx）解析。

将解析逻辑独立为单独模块，而非嵌入 routers/planner.py 的原因：
1. 解析逻辑包含超过 100 行基于表格外观的判断代码，与路由职责混合会使 planner.py 难以阅读。
2. 该模块纯函数实现，不涉及数据库操作，独立文件可支持命令行直接调试，无需启动服务。

支持的后端（按可用性自动降级，缺失不影响功能）：
- .xls：使用 xlrd（BIFF 格式，教务系统常见导出格式）
- .xlsx：使用 openpyxl（OOXML 格式）
- pandas：可选。若已安装，则使用其作为引擎读取 DataFrame；未安装时直接调用前两者。

不依赖 pandas 的原因：
- 若脚本首行包含 `import pandas as pd`，而 requirements.txt 仅列出 xlrd / openpyxl 两个引擎，且依赖探测未包含 pandas，用户机器上将无法安装 pandas。导入表格时出现 ModuleNotFoundError，兜底文案会误判为「文件损坏」。
- 更严重的是，即使多次重装也无法解决：依赖探测未通过时不会触发安装。

根本解决方法不是将 pandas 添加至依赖清单，而是使功能不依赖 pandas：pandas 仅用于打开工作簿、遍历单元格，而 xlrd / openpyxl 本身即可完成相同功能，且为真正的解析引擎。pandas 仅作为包装层。

当前实现：pandas 存在时优先使用（代码更简洁），不存在时自行读取——两种方式生成完全一致的二维表，下游解析逻辑无需修改。

仅解析第一个 sheet。原因见 _pick_sheet 注释。
"""
from __future__ import annotations

import re
from typing import Optional

# 课程名后面跟的周次备注，形如：
#   "14-15周(全部)" "2-3,6-8周(全部)" "1,3,10周(全部)" "5周(全部)"
# 课名与周次之间用换行分隔（单元格内换行）。
_WEEK_NOTE_RE = re.compile(r"^\d[\d,\-，－]*周")

# 「[实践学时]」「[理论学时]」这类后缀，同一门课的不同学时类型
# 在课表里算两条独立记录，**要保留**（上课时间/地点确实不同），
# 只是在识别「是不是同一门课」时忽略。
_TAG_RE = re.compile(r"[\[【(（](实践|理论|实验)学时[\]】)）]")

# 表头里「上午/下午/晚上」出现的位置
_PERIOD_WORDS = ("上午", "下午", "晚上")
# 星期表头：一 二 三 四 五 六 日
_WEEKDAY_HEADERS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}

# 星期表头的各种写法。各校模板不统一，/常见的有：
#     "一" 阳光学院这份就是（最简）
#     "星期一" 最常见的全称
#     "周一" 最口语的简写
#     "周1" "星期1" 数字写法（有些教务系统导出就是数字）
#     "一\n周一" 单元格里换行塞了两行
#     "星期一(9/7)" 还带日期
#
# 为什么要单独做这个：只认 `v in _WEEKDAY_HEADERS`（要求整格**正好**
#    是一个「一」字）时，模板写「星期一」就找不到表头行，
#    用户拿到的是「没在这张表里找到「星期一~日」的课表格子」—— 提示里写着
#    「星期一」，而表格里实际就是「星期一」，只会更懵。
_WEEKDAY_PREFIX_RE = re.compile(r"^(?:星期|周|礼拜)\s*")
_WEEKDAY_DIGIT_RE = re.compile(r"^(?:星期|周|礼拜)?\s*([1-7])\s*(?:$|[\s(（])")


def parse_weekday(value) -> int | None:
    """把星期表头的一格解析成 1..7；不是星期表头就返回 None。

    宽容度对齐 parse_period()：整格**包含**星期信息即可，不要求正好一个字。
    解析不出返回 None —— 绝不抛异常，一格脏值不能毁掉整张表。
    """
    if value is None:
        return None
    t = str(value).strip()
    if not t:
        return None

    # 多行单元格（"一\n周一"）逐行试，取第一个能认出来的
    for line in [p.strip() for p in re.split(r"[\r\n]+", t) if p.strip()] or [t]:
        # 去掉「星期/周/礼拜」前缀 + 可能的括号备注（"星期一(9/7)"）
        core = _WEEKDAY_PREFIX_RE.sub("", line)
        core = re.split(r"[(（\s]", core)[0].strip()
        if core in _WEEKDAY_HEADERS:
            return _WEEKDAY_HEADERS[core]
        m = _WEEKDAY_DIGIT_RE.match(line)
        if m:
            n = int(m.group(1))
            return 7 if n == 0 else n

    # 兜底：整格正好是一个数字 1..7（有些系统表头就是 1 2 3 4 5）
    if t.isdigit() and 1 <= int(t) <= 7:
        return int(t)
    return None

# 「第几节」这一格存在多种格式。各学校教务模板不统一，常见格式包括：纯数字（如"1"）、带「第」「节」二字（如"第1节"）、连排数字（如"1-2"、"1~2"、"1—2"）、连排数字加顿号/逗号（如"1,2"）、连排数字加「节」字（如"1-2节"）、汉字（如"一"）、带分段前缀（如"上午1"）。解析失败时返回 None，由调用方处理异常情况。 否则一个格子写错就让整张表导入失败）。
_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12}

# 「08:10-08:55」「8:10」这种**时钟时间**不是节次。
# parse_period 若取开头第一个数字，时间列
#   （不少学校的模板把它放在节次列右边）会被判成「节次列」——
#   整张表的课全落到「第 8 节」「第 10 节」，表现为课表错位，
#   而导入提示一句都不报。只在**整格以时间开头**时拒绝：
#   「第1节（08:10）」仍然按 1 解析。
_CLOCK_RE = re.compile(r"^\d{1,2}\s*[:：]\s*\d{1,2}")


def parse_period(value) -> int | None:
    """
将「第几节」格子的文本解析为 1..12 的整数，解析失败时返回 None。

这是唯一一处「节次文字 -> 数字」的解析入口。路由层直接使用 `int(period)` 时，若格子非纯数字将抛出 ValueError，最外层异常处理将捕获并显示「这个表格读不了，可能是文件损坏或格式太特殊」——明明是「第1节」等直观内容，却提示文件损坏，用户无法自查。因此解析需宽容，失败时由上层标记异常。

解析规则：取连排数字的首节（如"3-4" -> 3）。课表一个格子无法容纳两节课，落到首节让用户核对时自行调整，优于整条信息丢失。
"""
    if value is None:
        return None
    # 数字直接返回（Excel 单元格可能是 float，如 3.0）
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        n = int(value)
        return n if 1 <= n <= 12 else None

    s = str(value).strip()
    if not s:
        return None

    # 时钟时间（"08:10-08:55"、"8:10:00"）不是节次，见 _CLOCK_RE 的说明
    if _CLOCK_RE.match(s):
        return None

    # 抹掉「第」「节」「上午/下午/晚上」这些修饰，只留数字
    s = re.sub(r"[第节\s]", "", s)
    s = re.sub(r"^(上午|下午|晚上|中午)", "", s)

    # 汉字数字（整格就是「三」这种）
    if s in _CN_NUM:
        return _CN_NUM[s]

    # 取开头第一个 1~2 位数字：'3-4' / '3,4' / '3、4' / '3节' 都能命中
    m = re.search(r"\d{1,2}", s)
    if not m:
        return None
    n = int(m.group(0))
    return n if 1 <= n <= 12 else None


def looks_like_period(value) -> bool:
    """这一格是否「看起来是个节次」（用于判定节次列 / 课名行）。"""
    return parse_period(value) is not None


class _Iat:
    """替身：让 `grid.iat[r, c]` 这种**下标语法**能跑。

    pandas 的 `.iat` 是支持 `[]` 的**属性**（`df.iat[r, c]`），不是方法
    （不是 `df.iat(r, c)`）。下游有几十处下标写法，所以这里实现
    `__getitem__` 接住 (r, c) 元组 —— 只提供方法会让它们全部报
    `TypeError: 'method' object is not subscriptable`。
    """

    __slots__ = ("_rows",)

    def __init__(self, rows: list[list[str]]):
        self._rows = rows

    def __getitem__(self, key):
        r, c = key
        if r < 0 or r >= len(self._rows):
            return ""
        row = self._rows[r]
        if c < 0 or c >= len(row):
            return ""
        v = row[c]
        return "" if v is None else v


class _Grid:
    """极薄的二维表包装，只提供下游用到的两个能力：`.shape` 与 `.iat[r, c]`。

    为什么要造这个东西：整个解析逻辑（_extract_grid / _read_cells 等上百行）
    都在用 `df.shape` 和 `df.iat[r, c]` 读格子。只要有这两个，pandas 的
    DataFrame 和自己读出来的二维 list 就是可以互换的 ——
    于是「没有 pandas」时，下面的代码**一行都不用改**。

    刻意不实现更多方法：接口越窄，两种后端行为不一致的风险越小。
    """

    __slots__ = ("_rows", "iat")

    def __init__(self, rows: list[list[str]]):
        self._rows = rows
        self.iat = _Iat(rows)

    @property
    def shape(self) -> tuple[int, int]:
        n = len(self._rows)
        m = max((len(r) for r in self._rows), default=0)
        return n, m


class _Book:
    """自带的「工作簿」：只有 sheet_names 和 parse(name)，够 _pick_sheet 用。

    用 xlrd（.xls）或 openpyxl（.xlsx）把**所有工作表**读成二维字符串表，
    再按需返回。不做任何智能处理 —— 所有「哪张表是课表」的判断留在
    _pick_sheet 里，两条后端共享同一套逻辑，行为一致。
    """

    def __init__(self, sheets: dict[str, _Grid]):
        self._sheets = sheets
        self.sheet_names = list(sheets.keys())

    def parse(self, name: str, header=None, dtype=None):    # noqa: ARG002
        # header/dtype 是为了跟 pandas 的签名对齐，这里不需要：
        # 自带的 _Grid 永远不给表头、永远给字符串。
        return self._sheets[name]


def _open_workbook(data: bytes, warnings: list[str]):
    """打开 Excel，返回一个「有 sheet_names / parse()」的对象。

    优先 pandas（它最懂文件类型与引擎搭配）；没有 pandas 就自己来，
    按文件魔数判断该用 xlrd 还是 openpyxl。

    两条路都失败时才抛 ValueError（文案是给用户看的，不是给开发者看的）。
    """
    import io

    # ── 路线 1：有 pandas 就用它 ──
    try:
        import pandas as pd
        return pd.ExcelFile(io.BytesIO(data))
    except ImportError:
        pass                       # 没装 pandas，走下面的自带实现
    except Exception as exc:       # noqa: BLE001
        # pandas 在，但打不开这个文件（损坏 / 根本不是 Excel）。
        # pandas 的报错里如果提到引擎，说明是引擎缺失，文案要指到点子上。
        msg = str(exc)
        if "xlrd" in msg or "openpyxl" in msg or "Missing optional dependency" in msg:
            warnings.append("服务器缺少 Excel 解析引擎（xlrd / openpyxl）。")
            raise ValueError(
                "服务器缺少 Excel 解析组件，暂时读不了表格。"
                "可以先把表格另存为 CSV 再导入（文件 → 另存为 → CSV UTF-8）。"
            ) from exc
        raise ValueError("这个文件打不开，可能不是有效的 Excel 文件，或者已经损坏。") from exc

    # ── 路线 2：没有 pandas，自己读 ──
    #
    # 按文件头判断格式，比看扩展名可靠：用户可能把 .xls 改名成 .xlsx。
    #   .xls (OLE2 复合文档) 头：D0 CF 11 E0 A1 B1 1A E1
    #   .xlsx / .xlsm (ZIP) 头：50 4B 03 04 ("PK\x03\x04")
    is_zip = data[:4] == b"PK\x03\x04"
    is_ole2 = data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

    if is_ole2:
        return _read_with_xlrd(data)
    if is_zip:
        return _read_with_openpyxl(data)

    # 当无法识别「第几节」时，采用 pandas 外的兜底判断，向用户提供明确提示。   # （微信有时会把文件包成 HTML，或者用户把 txt 改名成 xls。）
    raise ValueError("这个文件打不开，可能不是有效的 Excel 文件，或者已经损坏。")


def _read_with_xlrd(data: bytes) -> "_Book":
    """使用 xlrd 读取老版 .xls（OLE2 / BIFF）格式——教务系统常见导出格式。"""
    try:
        import xlrd
    except ImportError as exc:
        raise ValueError(
            "服务器缺少读取 .xls 的组件（xlrd），暂时读不了这张表。"
            "可以先把表格另存为 .xlsx 或 CSV 再导入"
            "（Excel 里：文件 → 另存为 → 选择格式）。"
        ) from exc

    sheets: dict[str, _Grid] = {}
    try:
        book = xlrd.open_workbook(file_contents=data)
    except Exception as exc:                                  # noqa: BLE001
        raise ValueError("这个文件打不开，可能不是有效的 Excel 文件，或者已经损坏。") from exc

    for name in book.sheet_names():
        sh = book.sheet_by_name(name)
        if sh.nrows > MAX_ROWS or sh.ncols > MAX_COLS:
            raise ValueError(
                f"工作表「{name}」有 {sh.nrows} 行 × {sh.ncols} 列，"
                f"超出课表的正常范围（上限 {MAX_ROWS} 行 × {MAX_COLS} 列）。"
                "请确认选的是课表，而不是成绩单或通讯录。"
            )
        rows: list[list[str]] = []
        for r in range(sh.nrows):
            row = []
            for c in range(sh.ncols):
                v = sh.cell_value(r, c)
                # xlrd 会把数字读成 float（如 1.0），日期读成 float。
                # 这里统一转成「像 Excel 里显示的那样」的干净字符串，
                # 否则 1.0 这种值会污染后面 parse_period / parse_weekday 的判断。
                row.append(_cell_to_text(v, sh.cell_type(r, c), book.datemode))
            rows.append(row)
        sheets[str(name)] = _Grid(rows)
    return _Book(sheets)


def _read_with_openpyxl(data: bytes) -> "_Book":
    """用 openpyxl 读 .xlsx / .xlsm。"""
    try:
        import openpyxl
    except ImportError as exc:
        raise ValueError(
            "服务器缺少读取 .xlsx 的组件（openpyxl），暂时读不了这张表。"
            "可以先把表格另存为 CSV 再导入（文件 → 另存为 → CSV UTF-8）。"
        ) from exc

    import io

    sheets: dict[str, _Grid] = {}
    try:
        # data_only=True：取**公式的计算结果**而不是公式本身。
        # 教务模板里偶尔有 =SUM() 这类公式格，读公式文本会得到 "=SUM(...)"
        # 这种没意义的字符串，干扰节次/星期的识别。
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    except Exception as exc:                                  # noqa: BLE001
        raise ValueError("这个文件打不开，可能不是有效的 Excel 文件，或者已经损坏。") from exc

    try:
        for ws in wb.worksheets:
            # max_row 在 read_only 模式下不一定准确，但它足够挡住「整本账」级别的表；
            # 真正的上限还要在逐行累加时判一次（见下）。
            if (ws.max_row or 0) > MAX_ROWS * 2:
                raise ValueError(
                    f"工作表「{ws.title}」行数太多（{ws.max_row} 行），"
                    f"课表不会超过 {MAX_ROWS} 行。请确认选错了文件没有。"
                )
            rows = []
            for row in ws.iter_rows(values_only=True):
                if len(rows) > MAX_ROWS:
                    raise ValueError(
                        f"工作表「{ws.title}」超过 {MAX_ROWS} 行，"
                        "不像是一张课表。请确认选错了文件没有。"
                    )
                rows.append([_cell_to_text(v, None, None) for v in row])
            sheets[str(ws.title)] = _Grid(rows)
    finally:
        try:
            wb.close()          # read_only 模式必须关，否则文件句柄泄漏
        except Exception:       # noqa: BLE001
            pass
    return _Book(sheets)


def _cell_to_text(value, ctype=None, datemode=None) -> str:
    """把单元格值转成干净的字符串。

    这里最容易出的事是「1.0」这种浮点尾巴。
    xlrd 把数字统一读成 float，于是表里的「第 1 节」会变成 "1.0"，
    下游 parse_period("1.0") 虽然能兜住（它只取第一个数字），
    但课名、教室号里混进 ".0" 就难看了（"306.0" 不是教室号）。
    所以整数型 float 一律去掉小数点；空值统一成空串。

    datemode 是 xlrd 的日期基准（1900/1904），只有真的拿到日期类型时才用得上；
    这里的表格是课表，基本不会有日期格，但传进来不会有害。
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        # 1.0 -> "1"；1.5 -> "1.5"（保留非整数）
        if value.is_integer():
            return str(int(value))
        return repr(value)
    if isinstance(value, int):
        return str(value)
    return str(value).strip()


# 一张课表最多能有多少行/列。教务模板通常 10~30 行 × 8~10 列；
# 放大到几百倍仍然只是「挡 DOS」，不会误伤任何真实课表。
MAX_ROWS = 2000
MAX_COLS = 200


def parse_timetable_excel(data: bytes, filename: str = "", monday: str = "") -> dict:
    """
解析课表 Excel 文件生成课程列表，不存入数据库，直接传递给前端进行核对。

返回数据格式为 {"courses": [...], "warnings": [...], "sheet": "模版"}。其中 "courses" 字段结构与 /planner/import-image 的 ImportedCourse 完全一致，因此前端可使用相同的 toLocalCourse() + openReview() 流程进行处理。
"""

    warnings: list[str] = []

    # ── 打开工作簿 ────────────────────────────────────────────────
    #
    # 这里有**两条路**，产出完全一样的 _Book（只是薄的二维表包装）：
    #
    #   1) 有 pandas -> 让它选引擎（它最懂文件类型和引擎搭配）
    #   2) 没有 pandas -> 直接调 xlrd / openpyxl
    #
    # 为什么值得写两条：见模块头部的说明。简单说就是 —— 用户机器上
    # 少装了一个包，不该让整个「导入课表」功能废掉，更不该让用户
    # 反复重装而毫无效果。xlrd / openpyxl 才是真正的解析引擎，
    # pandas 在这里只是包装层，去掉它功能完全不受影响。
    book = _open_workbook(data, warnings)

    sheet_name, df = _pick_sheet(book, warnings)

    grid = _extract_grid(df, warnings)
    if not grid["columns"]:
        raise ValueError(
            "没在这张表里找到「星期一~日」的时间表格子。"
            "如果这是教务系统导出的原始表格，请确认第一个工作表就是时间表本身。"
        )

    courses = _read_cells(df, grid, warnings)
    if not courses:
        warnings.append("表格读通了，但所有格子里都没有课 —— 可能是空模板。")

    return {
        "courses": courses,
        "warnings": _dedupe(warnings),
        "sheet": sheet_name,
        "monday": monday or "",
    }


def _pick_sheet(xl, warnings: list[str]) -> tuple[str, "object"]:
    """
选取需要解析的工作表。

仅选取第一个工作表，不合并所有工作表。

遇到的问题：用户从教务系统导出的 .xls 文件中，第一个工作表通常是本学期的课表，后续可能包含上学期的或其他学院的残留表。同一文件中可能存在「2026-2027-1 网络工程」和「2025-2 经济管理学院」两张完全无关的表。若无脑合并，会导致两个学院的课混入同一张课表，且不会报错——用户需在上课时才发现多出不属于自己的课程。

优先按工作表名称中包含「模版/课表」进行筛选，若未找到匹配项，则使用第一个工作表，并提示用户确认。

`xl` 需满足「有 sheet_names、有 parse(name)」的对象要求——pandas 的 ExcelFile 和自定义的 _Book 对象均满足此要求。
"""
    names = list(xl.sheet_names or [])
    if not names:
        raise ValueError("这个 Excel 里没有任何工作表。")

    preferred = None
    for kw in ("模版", "模板", "课表", "课程表"):
        for n in names:
            if kw in str(n):
                preferred = n
                break
        if preferred:
            break
    picked = preferred or names[0]

    if len(names) > 1:
        others = [n for n in names if n != picked]
        warnings.append(
            f"这个表格有 {len(names)} 个工作表，我只读了「{picked}」，"
            f"其它（{('、'.join(str(o) for o in others[:3]))}）已跳过。"
            "如果时间表在别的工作表里，请在 Excel 里把那张表移到第一个再导入。"
        )
    return picked, _parse_sheet(xl, picked)


def _parse_sheet(xl, name: str):
    """把某张工作表读成「有 .shape / .iat 的二维表」。

    为什么要包一层：pandas 的 `ExcelFile.parse()` 返回 DataFrame，
    需要 `.fillna("")` 把空值变空串；而自带的 _Book 返回的 _Grid
    本来就保证是字符串。两条后端的收尾动作不同，统一在这里做，
    免得调用方还要关心「我用的是哪条后端」。
    """
    df = xl.parse(name, header=None, dtype=str)
    if hasattr(df, "fillna"):
        # pandas 路线：NaN -> ""，否则后面 str(nan) 会得到 "nan" 这种脏值
        return df.fillna("")
    return df


def _extract_grid(df, warnings: list[str]) -> dict:
    """定位课表网格：星期表头行 + 节次列 + 上午/下午/晚上 分段。

    真实表格长这样（阳光学院教务导出）：

        行2 | 课程名称 | 任课教师 | 学分 | 开课周次 | | | 一 二 三 四 五 六 日
        行3 | 计算机组成原理 | 郑骅 | 3 | 1-19 | 上午 | 1 | 课名... 教室...（每节次两行）
        行4 | 计算机操作系统 | ... | 3 | 1-19 | | 2 | （空，教室在下一行的「教室」行）

    左边 A~D 列（课程名称/任课教师/学分/开课周次）是**与右侧网格并行的课程总表**，
       同一门课在两处都出现。解析时**只用右侧网格**，否则每门课都会重复一遍。
       判定「哪列开始是网格」的依据就是找到星期表头行，从那里取列。
    """
    rows = df.shape[0]
    cols = df.shape[1]

    # 1) 找星期表头行：一行里出现 ≥5 个「星期X」（一/二/…/日、周一、星期1 都认）
    header_row = None
    header_cols: dict[int, int] = {}
    for r in range(rows):
        found = {}
        for c in range(cols):
            w = parse_weekday(df.iat[r, c])
            if w is not None:
                found[c] = w
        # 去重后要求覆盖 ≥5 个不同的星期，避免「星期一/星期二」被数成同一列
        if len(found) >= 5 and len(set(found.values())) >= 5:
            header_row, header_cols = r, found
            break

    if header_row is None:
        return {"header_row": None, "columns": {}, "slot_col": None, "period_sep": {}}

    grid_start = min(header_cols)             # 星期表头最左边那一列（周一）
    slot_col = None
    # 从星期表头向左查找节次列，避免深入到 A~D 列的课程总表。判定节次列的标准为整列多数非空格子符合节次特征，而非单个格子。具体方法：若某列存在恰好为 1 位数字的格子（如 3、2），则抽取前 5 行进行「存在任一格像节次」的判断，防止将学分列误判为节次列。判定依据为「这一列的绝大多数非空格子都像节次」，可显著降低误判率。
    #
    # 但该方法在仅有一行课程的小表上可能失效：当整列仅有一个非空格时，由于 max(2, ...) 要求至少 2 票，无法满足条件，导致 slot_col=None，无法识别单门课程。   #    所以下面补一个「单行也认」的兜底（见 else if hit == len(non_empty) == 1）。
    best = None
    for c in range(grid_start - 1, -1, -1):
        vals = [str(df.iat[r, c]).strip()
                for r in range(header_row + 1, rows)]
        non_empty = [v for v in vals if v and v != "教室"]
        if not non_empty:
            continue
        hit = sum(1 for v in non_empty if looks_like_period(v))
        # 严格多数票：表里有多个节次行时走这条，稳
        if hit >= max(2, int(len(non_empty) * 0.6)):
            slot_col = c
            break
        # 兜底方案：当这一列全部非空格子均符合节次特征，且仅存在一行课程时，采用此方法。       # 条件是「100% 命中」而不是「50%」，所以不会把学分列（3、2）误认进来。
        if hit == len(non_empty) == 1:
            best = best if best is not None else c
    if slot_col is None and best is not None:
        slot_col = best

    # 2) 找「上午/下午/晚上」所在的列（用来判断节次属于哪一段）
    period_col = None
    for c in range(grid_start):
        for r in range(header_row + 1, rows):
            if str(df.iat[r, c]).strip() in _PERIOD_WORDS:
                period_col = c
                break
        if period_col is not None:
            break

    period_sep: dict[int, str] = {}
    if period_col is not None:
        for r in range(header_row + 1, rows):
            w = str(df.iat[r, period_col]).strip()
            if w in _PERIOD_WORDS:
                period_sep[r] = w

    # 3) 判断「节次列的数字是大节还是小节」—— 决定一节课要占 1 格还是 2 格。
    #
    # 背景：
    #   阳光学院教务导出的表格里，**一节课的格子是上下合并的**，节次列写
    #   `1,2,3,...,12`，但课程只出现在奇数行：
    #
    #       行3 | 1 | 数据库原理与应用 / 14-15周 <- 这门课实际占第 1-2 小节
    #       行4 | 2 | (空，是上一行合并下来的)
    #       行5 | 教室| 软件工程实验室二(启智楼306)
    #       行6 | 3 | 数据库原理与应用 / 1周 <- 占第 3-4 小节
    #       行7 | 4 | (空)
    #
    #   也就是说：节次列的 1、2 是**同一大节的两个小节**，课程单元格把
    #   它们合并了。而库里 TimeSlot 是**逐小节**的（第一节/第二节/第三节…），
    #   所以「表格第 1 行」对应的是库里的 2 个槽，不是 1 个。
    #
    #   如果按「1 行 = 1 小节」导入，课会落到第一、三、五、七节上，
    #   表现就是用户看到的「**每个格子只有一节、隔一格才有课**」——
    #   实际课表上是连堂两节，系统里却显示成一节。
    #
    # 判据（不用猜，看的是表格的**物理结构**）：
    #   有「教室」行 => 这是「一大节两行（课名行 + 教室行）」的模板，
    #   节次列的数字就是**大节序号**（1,2,3... 每个大节含 2 个小节）。
    #
    #   这个判据很稳：没有教室行的模板（那种节次直接是连续小节）本来就不会
    #   出现「教室」这个关键字，而它的节次列数字也不会成对出现。
    has_loc_row = any(
        str(df.iat[r, slot_col]).strip() == "教室"
        for r in range(header_row + 1, rows)
    ) if slot_col is not None else False

    return {
        "header_row": header_row,
        "columns": header_cols,
        "slot_col": slot_col,
        "period_sep": period_sep,
        "big_period": has_loc_row,
    }


def _read_cells(df, grid: dict, warnings: list[str]) -> list[dict]:
    """按「节次两行一组」读网格，产出课程列表。

    真实表格的节次是**上下两行一组**，但顺序和直觉相反 ——
       是「课名行在前、地点行在后」，而且地点行专门用一格文字标出「教室」：

        行3 col5='1' col6='数据库原理与应用 / 14-15周…' ← 第1节 课名行
        行4 col5='2' col6='' ← 第2节 没课
        行5 col5='教室' col6='软件工程实验室二(启智楼306) …' ← 地点行（属于第1节）

       也就是说：**地点行跟在整组课名行之后**，靠 col5 那一格的「教室」二字定位，
       它描述的是**上面那一节**（或上面那几节共享）的地点，不是下面那一节。
       所以读到「教室」行时，要把它贴给**紧邻的上一个节次**，不能往后贴。

       换行分隔的多门课与地点一一对应（第 i 门课配第 i 个地点）。
    """
    header_row = grid["header_row"]
    columns = grid["columns"]
    slot_col = grid["slot_col"]
    if slot_col is None:
        # ---------------------------------------------------------------
        # 兜底方案：当无法识别整张表中的「第几节」信息，但表格中存在课程数据时。
        # ---------------------------------------------------------------
        # 触发场景：节次列包含 parse_period 无法识别的文本（如"上午"、"一"），或该列完全为空（模板仅绘制网格，节次信息位于其他位置）。
        #
        # 直接返回空列表并提示「已跳过」时，用户观察到表中有课程但导入后课程全部丢失，提示信息无法指导用户进行后续操作，比报错更难排查。
        #
        # 当前处理方式：放宽「课名行」的判定标准为「该行在网格中存在非空课名」，将节次统一设置为 1（即当天第一节课），并向用户明确显示课程数量。       # 需要手动改节次**。优先导进来让用户改，也不要静默丢掉。
        return _read_cells_no_period(df, grid, header_row, columns, warnings)

    return _read_cells_from(df, grid, slot_col, header_row, columns, warnings)


def _read_cells_no_period(df, grid: dict, header_row: int, columns: dict,
                          warnings: list[str]) -> list[dict]:
    """
无法识别节次时的备用读取方法：按「行内包含课名」进行收集，节次统一记为 1。

仅在确实没有更可靠的节次判据时使用此方法。所有课程将挂载到当天的第一节，因此必须配合显眼的提示，要求用户核对表格内容进行修改，不能自动处理。
"""
    skip_rows = {"教室", "上午", "下午", "晚上"}
    courses: list[dict] = []
    # 「教室」行本身不是课，它给的是**上一行**的教室。先把它认出来并跳过，
    # 同时把地点记下来给上面那条课名行用 —— 不然教室会被当成课名导进去。
    loc_rows: dict[int, dict[int, str]] = {}
    for r in range(header_row + 1, df.shape[0]):
        if "教室" in {str(df.iat[r, c]).strip() for c in range(df.shape[1])}:
            loc_rows[r] = {c: str(df.iat[r, c]).strip() for c in columns}

    for r in range(header_row + 1, df.shape[0]):
        if r in loc_rows:
            continue
        row_vals = [str(df.iat[r, c]).strip() for c in columns]
        if not any(v and v != "nan" for v in row_vals):
            continue
        # 跳过纯标记行（整行只有 上午/下午/晚上 这类分段词）
        non_mark = [v for v in row_vals if v and v != "nan" and v not in skip_rows]
        if not non_mark:
            continue
        # 这一行的教室：往下找最近的「教室」行（与主路径同一套行序约定）
        loc_cells: dict[int, str] = {}
        for rr in sorted(loc_rows):
            if rr > r:
                loc_cells = loc_rows[rr]
                break
        for c, weekday in columns.items():
            cell = str(df.iat[r, c]).strip()
            if not cell or cell == "nan" or cell in skip_rows:
                continue
            for item in _split_cell(cell, loc_cells.get(c, "")):
                item["weekday"] = weekday
                # 节次未知 -> 挂当天第一节（order_no 3），并交给上层标黄
                item["slot_order"] = 1
                item["period"] = ""
                courses.append(item)

    merged = _merge_same_course(courses, warnings)
    if merged:
        warnings.append(
            f"这张表的「第几节」这一列看不出来（写的不是 1/2/3 这种数字），"
            f"已先把 {len(merged)} 门课按「当天第一节」导入。"
            "导入后请在核对表里把节次改成实际的上课时间。"
        )
    return merged


def _read_cells_from(df, grid: dict, slot_col: int, header_row: int,
                     columns: dict, warnings: list[str]) -> list[dict]:
    """拿到确定的 (slot_col, header_row, columns) 后，真正扫网格。

    从 `_read_cells` 拆出来，唯一的目的是让「节次列没认出来」时还能换个
    判据**再试一次**（见 _read_cells 里的重试逻辑）—— 那条路径需要
    用另一套 slot_col/columns 重进一次本函数，而不是重写一遍扫描。
    """
    rows = df.shape[0]
    courses: list[dict] = []
    period_of_row: dict[int, str] = {}
    cur_period = ""
    for r in range(header_row + 1, rows):
        cur_period = grid["period_sep"].get(r, cur_period)
        period_of_row[r] = cur_period

    # 先把「课名行」和「教室行」的行号都摸出来。
    name_rows: list[tuple[int, int]] = []      # (行号, 节次)
    loc_rows: dict[int, dict[int, str]] = {}   # 行号 -> {列号: 地点文字}

    for r in range(header_row + 1, rows):
        v = str(df.iat[r, slot_col]).strip()
        if v == "教室":
            loc_rows[r] = {c: str(df.iat[r, c]).strip() for c in columns}
        else:
            n = parse_period(v)
            if n is not None:
                name_rows.append((r, n))

    # 逐个课名行绑定地点：往**下**找最近的一条「教室」行即可。
    # 因为「教室」行必定属于它上面那组课名（见上面的行序示例），
    # 而下一个节次的课名行若没课就是个空格子，不会成为 name_rows 的一员。
    for r, period in name_rows:
        loc_cells: dict[int, str] = {}
        for rr in sorted(loc_rows):
            if rr > r:
                loc_cells = loc_rows[rr]
                break
        for c, weekday in columns.items():
            cell = str(df.iat[r, c]).strip()
            if not cell:
                continue
            loc_text = loc_cells.get(c, "")
            for item in _split_cell(cell, loc_text):
                item["weekday"] = weekday
                item["slot_order"] = period
                item["period"] = period_of_row.get(r, "")
                # 见 _extract_grid 里 big_period 的说明：这份表是「一大节两行」，
                # 节次列的数字是大节序号，一门课实际横跨 2 个小节。
                item["slot_span"] = 2 if grid.get("big_period") else 1
                courses.append(item)

    return _merge_same_course(courses, warnings)


# 判定某行是否为地点信息——仅当地点信息写入课名格子时使用。
#
# 部分教务模板将「课名 / 周次 / 地点」三行信息合并至同一格子（无单独的「教室」行）。若将每行非周次文本均视为课名，则「博文楼-301」可能被误判为第二门课。判定标准需包含「场所词 + 门牌号」（或无号的场地词），仅识别「馆/楼」不足以准确判断。   课名里出现「图书馆学」「体育馆」这类词时不能误判。
_PLACE_WORD_RE = re.compile(r"(楼|室|馆|场|厅|中心|机房|实验室|校区|操场|基地)")
_PLACE_NO_RE = re.compile(r"\d{2,4}|[A-Za-z]\s*-?\s*\d{2,3}")
_ONLINE_PLACE_RE = re.compile(r"^(线上|网课|网络课|慕课|腾讯会议|钉钉直播|学习通)$")


def _looks_like_place(line: str) -> bool:
    s = str(line or "").strip()
    if not s or len(s) > 32:
        return False
    if _ONLINE_PLACE_RE.match(s):
        return True
    if not _PLACE_WORD_RE.search(s):
        return False
    # 有门牌号，或是「操场 / 校区 / 基地」这类不带号也认得出的场地
    return bool(_PLACE_NO_RE.search(s)) or bool(
        re.search(r"(操场|体育场|田径场|校区|基地)", s))


def _split_cell(cell: str, loc_text: str) -> list[dict]:
    """拆开一个格子：可能含多门课，地点与课名按出现顺序一一对应。

    格子内容示例（多门课、课名后跟周次备注）：
        数据库原理与应用
        14-15周(全部)
        计算机网络
        2-3,6-8周(全部)
        计算机组成原理[实践学时]
        6,8,10周(全部)

    地点格：
        软件工程实验室二(启智楼306) 知行楼B（原工B）-302 基础实验室1(启智楼101) 线上

    课名与周次备注是**两行**（课名行 + 周次行），不是同一行。
       所以按行遍历，遇到「以数字开头且含周」的行就把它当成上一条的备注。
    """
    lines = [ln.strip() for ln in str(cell).split("\n")]
    lines = [ln for ln in lines if ln]
    if not lines:
        return []

    # 地点：地点格是**空格分隔**的一串，但地点名内部也可能有空格
    # （如「知行楼B（原工B）-302」没空格，而「软件工程实验室二(启智楼306)」也没有）。
    # 这份表格地点之间用单个空格分隔、地点内部无空格，直接 split 即可。
    locations = [x for x in re.split(r"\s+", loc_text) if x] if loc_text else []

    items: list[dict] = []
    pending: Optional[dict] = None
    for ln in lines:
        if _WEEK_NOTE_RE.match(ln):
            # 周次备注行 -> 补到上一条
            if pending is not None:
                pending["weeks"] = (pending.get("weeks", "") + " " + ln).strip()
            continue
        # 地点写在格子里的情况（没有单独的「教室」行）：
        # 课名之后出现的「博文楼-301」是上一条课的地点，不是另一门课。
        if loc_text == "" and pending is not None and _looks_like_place(ln):
            if not pending.get("location"):
                pending["location"] = ln
            continue
        if pending is not None:
            items.append(pending)
        pending = {"name": ln, "weeks": "", "uncertain": []}
    if pending is not None:
        items.append(pending)

    # 地点按顺序贴；数量不一致时（常见于多门课共享地点格）多出来的忽略，
    # 缺的留空 —— 不猜，让用户在核对弹窗里补。
    # 不要把格子里自带的地点覆盖成空串：没有「教室」行时才靠它。
    for i, it in enumerate(items):
        if i < len(locations):
            it["location"] = locations[i]
        else:
            it.setdefault("location", "")
        it["teacher"] = ""
        it["building"] = ""
    return items


def _merge_same_course(courses: list[dict], warnings: list[str]) -> list[dict]:
    """同一格里的同一门课合并成一条（周次备注并起来）。

    为什么需要：一门课在一学期里可能「前 9 周周一上、后 9 周换教室」，
    教务导出的格子里就会把课名写两遍。对用户来说这是**一门课**，
    在核对弹窗里出现两条一模一样的行只会让人困惑。

    但 **不同星期 / 不同节次** 的绝不合并 —— 那是两次真实的上课。
       合并键 =（星期, 节次, 去标签后的课名）。
    """
    out: list[dict] = []
    index: dict[tuple, dict] = {}
    for it in courses:
        base = _TAG_RE.sub("", it["name"]).strip() or it["name"].strip()
        key = (it["weekday"], it["slot_order"], base)
        if key in index:
            prev = index[key]
            if it.get("weeks") and it["weeks"] not in prev.get("weeks", ""):
                prev["weeks"] = (prev.get("weeks", "") + " " + it["weeks"]).strip()
            if it.get("location") and not prev.get("location"):
                prev["location"] = it["location"]
            continue
        index[key] = it
        out.append(it)
    return out


def _dedupe(items: list) -> list:
    seen, out = set(), []
    for x in items:
        k = str(x)
        if k and k not in seen:
            seen.add(k)
            out.append(x)
    return out
