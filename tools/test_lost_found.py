#!/usr/bin/env python3
"""失物招领（审核 + 图片 + 我的发布）+ 管理员主页的契约测试。

跑法：python tools/test_lost_found.py

## 这个文件在钉什么

**1. 审核是硬门槛。** 用户发的启事是「未审核」，**不进公告板**；
   管理员通过后才出现在公告板。发布者能在 `/lostfound/mine` 看到它。
   这条不靠前端「不显示」——前端可以改，接口才是边界。

**2. 联系方式不能变成一份可爬的名单。**
   公共列表里 `contact` 必须是空串，只有发布者本人与管理员拿得到原文。

**3. 图片只认上传接口产出的 URL。**
   外链 / `../` 一律拒；删启事要把文件也删掉（不然 uploads/ 会越攒越多）。

**4. 只有本人能关 / 删自己的启事。**
   后台不提供账号管理（列表 / 重置密码 / 注销别人）：这一组断言反过来钉
   「这些接口不存在」，防止哪天又被加回来。

**5. 注销要带上新表。**
   `lost_items` 有 user_id，`user_purge` 应该自动发现它 —— 真跑一次
   **用户自己**注销（DELETE /auth/account），断言启事与图片被删、账号登不进去。

**6. 用户侧入口真的接上了。**
   地图页页签、食堂页页签都指向 lostfound.html（地图按钮排里不放）；
   公告与发布是两个可切换板块；「我发布的」有标记；「我的发布」有状态标记。

**7. 识图只用免费模型，而且宁缺毋滥。**
   `glm-4v` / `glm-4v-plus` 是付费的，配置里写了也要被挡掉（需求原文
   「不要切付费模型」）；送模型前压到长边 1024 并按 EXIF 转正；
   模型说 `item=false`、标题是「教室」、或只有一个 `kind=其他` 时，
   一律返回 ok=false —— 宁可让用户自己写，也别把「其他」两个字填进标题。

全程用 %TEMP% 下的临时库，不碰 backend/campus_ai.db。
向量库必须断掉：`.env` 指向真实云实例，临时库的 user_id 会误删真人的记忆。
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"

_TMP_DB = Path(tempfile.gettempdir()) / f"campus_lostfound_test_{os.getpid()}.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()
os.environ["DATABASE_URL"] = "sqlite:///" + _TMP_DB.as_posix()
os.environ["QDRANT_URL"] = ""
os.environ["QDRANT_API_KEY"] = ""
# 演示账号不算「普通用户」，会让计数对不上；这里只要 admin + 自己注册的人
os.environ["DEMO_USERNAME"] = ""
os.environ["DEMO_PASSWORD"] = ""
os.environ["ADMIN_USERNAME"] = "admin"
os.environ["ADMIN_PASSWORD"] = "zrc666"

sys.path.insert(0, str(BACKEND))

passed = 0
failed: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"  [PASS] {name}" + (f"  {extra}" if extra else ""))
    else:
        failed.append(name)
        print(f"  [FAIL] {name}" + (f"  {extra}" if extra else ""))


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def main() -> int:
    # ---------------- 静态：入口接上了没有 ----------------
    print("\n[1] 用户侧入口")
    nav_html = read(FRONTEND / "nav.html")
    canteen_html = read(FRONTEND / "canteen.html")
    lf_html = read(FRONTEND / "lostfound.html")
    lf_js = read(FRONTEND / "js" / "lostfound.js")
    lf_css = read(FRONTEND / "css" / "style.css")

    check("地图页有「失物招领」页签", 'href="lostfound.html">失物招领' in nav_html)
    # 用户圈出地图按钮排那颗按钮：「这里不要放失物招领」。
    # 入口只留页头那排页签一处；按钮排只放和地图本身有关的动作。
    check("★ 地图按钮排不再放失物招领（入口只留页签）",
          'class="btn ghost" href="lostfound.html"' not in nav_html)
    check("食堂页同一排页签也有失物招领", 'href="lostfound.html">失物招领' in canteen_html)
    check("失物招领页自己高亮当前页签",
          'class="subnav-pill active" href="lostfound.html"' in lf_html)
    check("页面有发布表单与地点字段",
          'id="lf-form"' in lf_html and 'id="lf-place"' in lf_html)
    check("公告板有搜索框（搜标题 / 描述 / 地点）",
          'id="lf-q"' in lf_html and 'type="search"' in lf_html)
    check("搜索框带放大镜图标（图标表里有 search）",
          'data-icon="search"' in lf_html
          and "search: `<circle" in read(FRONTEND / "js" / "icons.js"))
    check("搜索词发给后端，不在前端过滤（列表只取最近 50 条，前端过滤会漏）",
          'qs.set("q", lfQ)' in lf_js)
    check("搜索有结果条数、清空按钮与命中高亮",
          'id="lf-count"' in lf_html and 'id="lf-q-clear"' in lf_html
          and "function lfMark" in lf_js and "<mark>" in lf_js)
    check("连打时只认最后一次请求（迟到的旧响应丢掉）",
          "const seq = ++lfSeq" in lf_js and "if (seq !== lfSeq) return;" in lf_js)
    # 需求原文：「我是想要只能打字」。所以这里是**自由文本**：
    #   没有下拉、也没有 datalist —— 写「图书馆三楼」「博文楼 201」都行。

    check("★ 地点是自由文本，不是下拉 / datalist（需求原文「只能打字」）",
          '<input id="lf-place"' in lf_html
          and '<select id="lf-place"' not in lf_html
          and "lf-places" not in lf_html
          and "optgroup" not in lf_js)
    check("★ 发布按钮只留一颗（「只留发布」）",
          lf_html.count('id="lf-submit"') == 1
          and 'data-act="go-board"' not in lf_html
          and 'data-act="go-board"' not in lf_js)
    check("发布按钮居中（.lf-form-actions 用 justify-content:center）",
          "justify-content: center" in lf_css and ".lf-form-actions" in lf_css)
    # 交接提示只留「当面还」：转账 / 验证码 / 付款码是社会上的防电诈话术，
    # 放在校园公告板上既不像学生写的，也把同学关系说成了互相提防；
    # 「证件交给宿管或保卫处」同理不写。
    # 提示仍在两个板块外面（切到「发布」也看得到），也不做可关闭。
    safety = lf_html.split('class="lf-safety"', 1)[1].split("</p>", 1)[0]
    check("★ 公告板上面有一条交接提示（多半能找回来 / 约在食堂图书馆见一面）",
          "多半能找回来" in safety and "食堂" in safety and "图书馆" in safety)
    check("★ 不用社会上的防电诈话术（用户：「这是大学不是社会」）",
          all(w not in safety for w in ("转账", "验证码", "付款码", "身份证照片", "骗")))
    check("★ 也不写「交给宿管或保卫处」（用户：「这个不要」）",
          "宿管" not in safety and "保卫处" not in safety)
    check("★ 交接提示在两个板块外面（切到「发布」也看得到）",
          lf_html.index('class="lf-tabs-wrap"') < lf_html.index('class="lf-safety"')
          < lf_html.index('id="lf-panel-board"'))
    check("  交接提示不可关闭（没有关闭按钮 / 不读 localStorage）",
          "lf-safety-x" not in lf_html and "lfSafety" not in lf_js)
    check("★ 公告 / 发布是两个可切换板块（tab 语义）",
          'role="tablist"' in lf_html and 'id="lf-tab-post"' in lf_html
          and 'id="lf-panel-board"' in lf_html and 'id="lf-panel-post"' in lf_html)
    check("表单在「发布」板块里、列表在「公告板」板块里",
          lf_html.index('id="lf-panel-board"') < lf_html.index('id="lf-list"')
          < lf_html.index('id="lf-panel-post"') < lf_html.index('id="lf-form"'))
    check("★ 发布页底部有「我的发布」",
          'id="lf-mine-list"' in lf_html and "我的发布" in lf_html)
    check("★ 本人发布的启事有「我发布的」标记",
          "lf-badge-mine" in lf_js and "我发布的" in lf_js and "is-mine" in lf_js)
    check("★ 我的发布标了「未审核 / 已审核」",
          "lf-review" in lf_js and "reviewLabel" in lf_js
          and "is-pending" in lf_js and "is-approved" in lf_js)
    check("发布表单能选图片（最多 3 张）",
          'id="lf-image-input"' in lf_html and "multiple" in lf_html
          and "3 张" in lf_html)
    check("★ 选图后会自动上传并让 AI 认是什么",
          '"/lostfound/images"' in lf_js and '"/lostfound/recognize"' in lf_js
          and "runRecognize" in lf_js)
    check("AI 识别只填空字段，不覆盖用户写的字",
          "!titleEl.value.trim()" in lf_js and "!detailEl.value.trim()" in lf_js)
    check("板块切换记在地址栏（刷新不跳回公告板）",
          "#post" in lf_js and "replaceState" in lf_js)
    # 详情小窗
    check("★ 卡片整块可点，打开详情小窗（tabindex + aria-haspopup）",
          'tabindex="0" aria-haspopup="dialog"' in lf_js
          and 'id="lf-dlg"' in lf_html and "function openDetail" in lf_js)
    check("★ 小窗是真对话框语义（role=dialog / aria-modal / 标题关联）",
          'role="dialog"' in lf_html and 'aria-modal="true"' in lf_html
          and 'aria-labelledby="lf-dlg-title"' in lf_html)
    check("★ 卡里的「标记已解决 / 删除」不会顺带打开小窗",
          'if (t.closest("[data-act], a, button")) return null;' in lf_js)
    check("★ Esc / 点遮罩 / 关闭按钮都能关，关掉把焦点还回卡片",
          'if (ev.key === "Escape")' in lf_js and "back.focus()" in lf_js
          and "data-dlg-close" in lf_html)
    check("  关掉之后清空内容（不留上一条的字）",
          'lfEl("lf-dlg-body").innerHTML = ""' in lf_js)
    # 布局：页签跟内容左对齐、宽屏两列
    check("★ 公告板/发布页签不再跟表单一起居中",
          ".lf-tabs-wrap," not in lf_css and "#lf-panel-post { max-width: 732px" in lf_css)
    check("★ 宽屏公告板两列，空状态与骨架跨列",
          "grid-template-columns: repeat(2, minmax(0, 1fr))" in lf_css
          and "#lf-list > .empty" in lf_css)
    # 用户 ：「把去这里去掉」。启事卡片只留地点胶囊，
    # 不能再拼 nav.html?to= 深链 —— 认领是私下联系，不是线上下单。
    card_src = lf_js.split("function lfItemHtml", 1)[-1].split("function lfPhotosHtml", 1)[0]
    check("★ 启事卡不再有「去这里」跳地图的链接",
          "lf-go" not in lf_js and "nav.html?to=" not in lf_js
          and "去这里" not in card_src)
    check("地点胶囊还在（去掉的是按钮，不是地点）",
          "lf-place" in lf_js and "data-icon=\"pin\"" in lf_js)
    # 这句若对所有非本人显示，看完没有任何下一步 ——
    #   「想认领就去点位找人 / 管理员牵线」两条路都不成立（place 不是保管点，
    #   管理员页也没有牵线功能）。现在换成按 myClaim 分流的五种说法。
    check("★ 不再有「联系方式仅本人与管理员可见」这句死胡同",
          "联系方式仅本人与管理员可见" not in lf_js
          and "想认领？点开这条发起申请" in lf_js)
    check("★ 详情小窗里有认领区块（我要认领 / 查看申请）",
          "lfClaimBoxHtml" in lf_js and "我要认领" in lf_js
          and "data-act=\"claim-submit\"" in lf_js)
    check("★ 发布页底部有「我发出的认领」",
          'id="lf-myclaims-list"' in lf_html and "我发出的认领" in lf_html
          and "lfMyClaimRows" in lf_js)
    check("★ 申请人先交自己的联系方式，通过后才拿到对方的（单向）",
          "只给这条启事的发布者看" in lf_js and "lf-myclaim-contact" in lf_js)
    # 用户指着认领表单的输框说「怎么可能每个东西都这样」：
    #   占位提示若写成「卡套是深蓝色的，背面贴了一张小熊贴纸…」——
    #   一条**具体物品**的例子，套在雨伞/保温杯/耳机上全不对劲，还像被人预填过。
    #   占位只能讲「该写哪类细节」，不能预设物品。这条守住它。
    # 两套说法现在都收在 lfClaimWords 里，占位也跟着按启事类型分流。
    claim_ph = lf_js.split("function lfClaimWords", 1)[-1].split("function lfContactLineHtml", 1)[0]
    check("★ 认领输入框的提示不预设具体物品",
          "卡套" not in claim_ph and "贴纸" not in claim_ph
          and "颜色" in claim_ph and "磕碰" in claim_ph)
    # 拾获帖（别人捡到）说的是「这是我的」；寻物帖（别人丢了）说的是「我捡到了」。
    # 一套说法套两种帖子，寻物帖上就会让捡到东西的人证明东西是自己的。
    check("★ 认领的说法按启事类型分开（拾获=认领 / 寻物=我捡到了）",
          "想认领？点开这条发起申请" in claim_ph
          and "捡到了？点开这条告诉失主" in claim_ph
          and "是他的，通过" in claim_ph and "就是我丢的，通过" in claim_ph)
    check("★ 发布者处理完申请后如实说「通过」还是「婉拒」",
          "acceptedCount" in lf_js and "已通过 ${ok} 份" in lf_js
          and "被婉拒的不能再申请" not in lf_js)

    # ---------------- 静态：手机照片与输入法 ----------------
    print("\n[1.9] 手机直拍与中文输入")
    # 手机直拍往往 4~8 MB，服务端只收 3 MB。浏览器先缩到长边 1600 再传：
    #   原样传等于「拍一张就发」这条最自然的路走不通。
    check("★ 上传前在浏览器里先缩小（手机照片能直接发）",
          "async function lfShrink" in lf_js and "LF_EDGE = 1600" in lf_js
          and "await lfShrink(file)" in lf_js and "image/jpeg" in lf_js)
    check("★ 原始文件上限放宽，3 MB 只管压缩后的结果",
          "LF_RAW_MAX = 12 * 1024 * 1024" in lf_js
          and "send.size > 3 * 1024 * 1024" in lf_js)
    check("提示里不再让人以为手机照片传不上去",
          "单张不超过 3 MB" not in lf_html)
    # 拼音拼到一半就发请求 = 拿半截拼音搜，列表闪「没有匹配」
    check("★ 搜索框在输入法选字期间不发请求",
          "compositionstart" in lf_js and "compositionend" in lf_js
          and "if (composing) return" in lf_js)
    check("★ 选字中按 Esc 不会把整条搜索清掉",
          "if (composing || ev.isComposing || ev.keyCode === 229) return" in lf_js)

    # ---------------- 静态：管理员页与顶栏 ----------------
    print("\n[2] 管理员侧入口")
    ah_html = read(FRONTEND / "admin-home.html")
    ah_js = read(FRONTEND / "js" / "admin-home.js")
    alf_html = read(FRONTEND / "admin-lostfound.html")
    alf_js = read(FRONTEND / "js" / "admin-lostfound.js")
    common_js = read(FRONTEND / "js" / "common.js")

    # 需求原文：「账号管理页面不要了」「管理员弄个主页」
    check("★ 账号管理页与脚本都已删除",
          not (FRONTEND / "admin-accounts.html").exists()
          and not (FRONTEND / "js" / "admin-accounts.js").exists())
    check("★ 管理员有主页（运行指标 + 三个入口）",
          'id="ah-req"' in ah_html and 'id="ah-p95"' in ah_html
          and 'id="ah-qc"' in ah_html and "admin-data.html" in ah_html
          and "admin-feedback.html" in ah_html and "admin-lostfound.html" in ah_html)
    check("管理员主页自己不调账号接口",
          "/admin/users" not in ah_js and "/admin/stats" in ah_js)
    check("失物招领管理页存在且只有审核列表",
          'id="al-list"' in alf_html and 'id="al-form"' not in alf_html)
    check("★ 管理员界面没有发布表单（「管理员界面是审核，不用发布」）",
          "代发一条" not in alf_html and 'id="al-title"' not in alf_html)
    check("后端也没有管理员发布接口",
          '@admin_router.post("", response_model=LostItemOut)'
          not in read(BACKEND / "routers" / "lostfound.py"))
    check("★ 管理端筛选用「组标签 + 胶囊」（照测评记录页那一套）",
          'class="tr-filters"' in alf_html and 'class="tr-label"' in alf_html
          and alf_html.index('class="tr-label"') < alf_html.index('data-review="pending"'))
    check("管理端默认只看未审核",
          'data-review="pending"' in alf_html and 'alReview = "pending"' in alf_js)
    check("★ 管理端能通过 / 撤回审核",
          "/review" in alf_js and "通过并公开" in alf_js and "撤回审核" in alf_js)
    check("管理端列表显示发布人与联系方式",
          "x.username" in alf_js and "x.contact" in alf_js)
    check("★ 管理顶栏第一项是「主页」，且没有「账号管理」",
          'href="admin-home.html"' in common_js
          and "admin-accounts.html" not in common_js
          and ">账号管理</a>" not in common_js)
    # 名单不能再用「逐个枚举」的正则：数据页改名成 admin-data.html 后漏认，
    #   顶栏与「返回主页」一起变成用户的（线上发现）。
    check("adminView 标记认得管理页（名单含 <a>/nav 判断，不是硬编码正则）",
          "ADMIN_PAGES" in common_js and "admin-data.html" in common_js)
    # 需求原文：「回到的是管理员的主页，在用户视图的才是回到用户视图的主页」
    check("★ 顶栏按视角切换，「主页」落点跟着变",
          "showAdminNav" in common_js and "homeHref" in common_js
          and 'index.html?view=user' in common_js)

    # ---------------- 后端：路由与模型 ----------------
    print("\n[3] 后端接线")
    main_src = read(BACKEND / "main.py")
    lf_src = read(BACKEND / "routers" / "lostfound.py")
    admin_src = read(BACKEND / "routers" / "admin.py")
    export_src = read(BACKEND / "services" / "data_export.py")
    orm_src = read(BACKEND / "models" / "orm.py")
    img_src = read(BACKEND / "services" / "lostfound_images.py")

    check("main.py 注册了用户侧与管理员侧两条前缀",
          'prefix="/api/lostfound"' in main_src and 'prefix="/api/admin/lostfound"' in main_src)
    check("main.py 挂了 /uploads 静态目录",
          'app.mount("/uploads"' in main_src)
    check("用户侧路由挂了登录依赖",
          "router = APIRouter(dependencies=[Depends(get_current_user)])" in lf_src)
    check("管理员侧路由挂了 get_admin_user",
          "admin_router = APIRouter(dependencies=[Depends(get_admin_user)])" in lf_src)
    # 后台只做「看数字 + 回反馈 / 审核启事」：账号管理接口一旦回来，
    #   就等于任何管理员都能重设别人密码、删别人账号。
    check("★ 后台没有账号管理接口（/users 已删）",
          '@router.get("/users"' not in admin_src
          and '@router.delete("/users' not in admin_src
          and "reset-password" not in admin_src)
    check("后台不再 import purge_account（删除只走用户自己的 /auth/account）",
          "purge_account" not in admin_src)
    check("★ 联系方式只在本人 / 管理员 / 认领通过后下发",
          "visible = bool(admin_view or mine or released)" in lf_src)
    check("★ 公告板只查已审核", 'LostItem.review_status == "approved"' in lf_src)
    check("搜索在服务端做，标题 / 描述 / 地点三列都参与",
          "LostItem.title.like(like" in lf_src
          and "LostItem.detail.like(like" in lf_src
          and "LostItem.place.like(like" in lf_src)
    check("★ 用户发布的默认未审核", 'review_status="pending"' in lf_src)
    check("★ 图片只认上传接口生成的 UUID URL",
          "_URL_RE" in img_src and "MAX_PER_ITEM = 3" in img_src)
    check("上传按文件头判类型，不看 Content-Type",
          "_kind_of" in img_src and "PNG" in img_src)
    check("★ lost_items 有 user_id（注销自动带走，不留孤儿）",
          re.search(r'class LostItem[\s\S]*?user_id = Column', orm_src) is not None)
    # 认领申请也带 user_id：注销时 user_purge 靠反射自动发现，不用改注销代码。
    # 少了它，账号没了、用户申请认领时留的微信号还挂在别人的启事下面。
    check("★ lost_claims 也有 user_id（注销自动带走，不留联系方式）",
          re.search(r'class LostClaim[\s\S]*?user_id = Column', orm_src) is not None)
    check("数据导出也列了失物招领（注销前留一份）",
          '"lost_items"' in export_src and "lost_items_detail" in export_src)
    check("上传目录不进交付包（与打包脚本一致）",
          '"uploads"' in read(ROOT / "tools" / "gen_structure.py"))

    # ---------------- 真接口 ----------------
    print("\n[4] 真接口")
    from fastapi.testclient import TestClient
    from main import app
    from services.user_purge import user_models

    check("注销自动发现的表里有 lost_items 与 lost_claims",
          {"lost_items", "lost_claims"} <= {m.__tablename__ for m in user_models()})

    with TestClient(app) as c:
        def reg(name: str) -> dict:
            r = c.post("/api/auth/register",
                       json={"username": name, "password": "pass12345"})
            assert r.status_code == 200, r.text
            return {"X-Campus-Token": r.json()["access_token"]}

        alice, bob = reg("lf_alice"), reg("lf_bob")
        r = c.post("/api/auth/login", json={"username": "admin", "password": "zrc666"})
        adm = {"X-Campus-Token": r.json()["access_token"]}

        check("未登录看公告板是 401", c.get("/api/lostfound").status_code == 401)
        check("未登录不能发", c.post("/api/lostfound", json={"title": "x"}).status_code == 401)
        check("★ 账号列表接口已不存在", c.get("/api/admin/users", headers=adm).status_code == 404)
        check("普通用户进不了失物招领管理",
              c.get("/api/admin/lostfound", headers=alice).status_code == 403)
        check("普通用户不能审核",
              c.patch("/api/admin/lostfound/1/review", json={"review": "approved"},
                      headers=alice).status_code == 403)

        # ---- 图片 ----
        check("未登录不能上传图片",
              c.post("/api/lostfound/images",
                     files={"file": ("a.png", b"\x89PNG\r\n\x1a\n", "image/png")}
                     ).status_code == 401)
        r = c.post("/api/lostfound/images",
                   files={"file": ("a.txt", b"hello", "text/plain")}, headers=alice)
        check("非图片被拒（按文件头判断，不信 Content-Type）", r.status_code == 400)
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        r = c.post("/api/lostfound/images",
                   files={"file": ("a.png", png, "image/png")}, headers=alice)
        check("上传一张 png 成功",
              r.status_code == 200 and r.json()["url"].startswith("/uploads/lostfound/"),
              r.text[:80])
        img_url = r.json()["url"]
        check("上传的图片能通过 /uploads 访问", c.get(img_url).status_code == 200)

        # ---- 发布 -> 未审核 ----
        r = c.post("/api/lostfound", json={"kind": "lost", "title": "卡",
                                           "place": "图书馆"}, headers=alice)
        check("标题太短被拒（至少 2 字）", r.status_code == 400, r.text[:60])
        r = c.post("/api/lostfound", json={"kind": "lost", "title": "丢了一张卡",
                                           "place": ""}, headers=alice)
        check("没填地点被拒（否则看到的人不知道去哪儿找）", r.status_code == 400)

        r = c.post("/api/lostfound", json={"kind": "lost", "title": "丢了一张校园卡",
                                           "detail": "蓝色卡套", "place": "图书馆",
                                           "contact": "wx:alice", "images": [img_url]},
                   headers=alice)
        item = r.json()
        check("发一条成功", r.status_code == 200 and item["id"] > 0)
        check("★ 新发的是「未审核」", item["reviewStatus"] == "pending"
              and item["reviewLabel"] == "未审核")
        check("发布者自己看得到联系方式", item["contact"] == "wx:alice" and item["mine"])
        check("图片跟着启事一起存下", item["images"] == [img_url])

        r = c.get("/api/lostfound", headers=bob)
        check("★ 未审核的不出现在公告板",
              all(x["id"] != item["id"] for x in r.json()))
        r = c.get("/api/lostfound/mine", headers=alice)
        check("★ 发布者在「我的发布」里看得到（含未审核）",
              any(x["id"] == item["id"] and x["reviewStatus"] == "pending" for x in r.json()))
        r = c.get("/api/lostfound/mine", headers=bob)
        check("别人看不到我的发布", all(x["id"] != item["id"] for x in r.json()))

        # ---- 审核 ----
        r = c.get("/api/admin/lostfound?review=pending", headers=adm)
        check("★ 管理员默认视图（未审核）里能拿到",
              any(x["id"] == item["id"] for x in r.json()))
        got = next(x for x in r.json() if x["id"] == item["id"])
        check("管理员看得到联系方式与发布人",
              got["contact"] == "wx:alice" and got["username"] == "lf_alice")

        r = c.patch(f"/api/admin/lostfound/{item['id']}/review",
                    json={"review": "approved"}, headers=adm)
        check("通过审核", r.status_code == 200 and r.json()["reviewStatus"] == "approved")
        r = c.get("/api/lostfound", headers=bob)
        got = next((x for x in r.json() if x["id"] == item["id"]), None)
        check("★ 通过后才出现在公告板", got is not None)
        check("★ 别人看不到联系方式（空串 + visible=false）",
              bool(got) and got["contact"] == "" and got["contactVisible"] is False)
        check("别人能看到图片", bool(got) and got["images"] == [img_url])
        check("别人也不能改状态",
              c.patch(f"/api/lostfound/{item['id']}", json={"status": "closed"},
                      headers=bob).status_code == 403)
        check("别人不能删",
              c.delete(f"/api/lostfound/{item['id']}", headers=bob).status_code == 403)

        r = c.patch(f"/api/admin/lostfound/{item['id']}/review",
                    json={"review": "pending"}, headers=adm)
        check("可以撤回审核", r.status_code == 200 and r.json()["reviewStatus"] == "pending")
        r = c.get("/api/lostfound", headers=bob)
        check("★ 撤回后公告板上又看不到了",
              all(x["id"] != item["id"] for x in r.json()))
        c.patch(f"/api/admin/lostfound/{item['id']}/review",
                json={"review": "approved"}, headers=adm)

        r = c.patch(f"/api/lostfound/{item['id']}", json={"status": "closed"}, headers=alice)
        check("本人能标记已解决", r.status_code == 200 and r.json()["status"] == "closed")
        r = c.get("/api/lostfound?status=open", headers=bob)
        check("默认列表不含已解决的", all(x["id"] != item["id"] for x in r.json()))
        r = c.get("/api/lostfound?status=all", headers=bob)
        check("status=all 能翻到已解决的", any(x["id"] == item["id"] for x in r.json()))

        # ---- 「有没有人捡到 X」：真查公告板，且只列还没解决的 ----
        #   「能不能问某某物品有没有拾获，把已解决的排除掉」——这一段钉三件事：能查到 / 已解决的不列只报数 / 没过的审核也不列。
        # 三条都**直接写库**：走发布接口会撞「6 条/分钟」的限流（上面已经用掉
        #   几次），而这一段要验的是**检索口径**，不是发布接口 —— 发布与审核
        #   在本文件前面已经各验过一遍了。
        from database import get_session_factory
        from models.orm import LostItem, User as UserRow
        s = get_session_factory()()
        try:
            uid = int(s.query(UserRow).filter(UserRow.username == "lf_alice")
                      .one().id)

            def add_found(title: str, place: str, detail: str = "",
                          status: str = "open", review: str = "approved") -> int:
                row = LostItem(user_id=uid, kind="found", title=title,
                               detail=detail, place=place, contact="wx:alice",
                               status=status, review_status=review)
                s.add(row)
                s.commit()
                s.refresh(row)
                return int(row.id)

            umb_open = add_found("黑色折叠伞", "图书馆", "三楼自习区捡到")
            umb_closed = add_found("蓝格长柄伞", "博文楼", "201 教室",
                                   status="closed")
            cup_pending = add_found("白色保温杯", "食堂", review="pending")
        finally:
            s.close()

        def ask_plan(q: str) -> str:
            r = c.post("/api/planner/plan", json={"goal": q}, headers=bob)
            assert r.status_code == 200, r.text
            return r.json()["plan"]

        p_umb = ask_plan("有没有人捡到我的伞")
        check("★「有没有人捡到我的伞」列出公告板上未解决的招领",
              "黑色折叠伞" in p_umb and "图书馆" in p_umb, p_umb[:60])
        check("★★ 已解决的招领**不列**，只报数（用户明确要求）",
              "蓝格长柄伞" not in p_umb and "已解决" in p_umb
              and "1 条" in p_umb)
        p_cup = ask_plan("有没有人捡到保温杯")
        check("★ 没审核的启事也不进答案（和公告板同一条线）",
              "白色保温杯" not in p_cup and "现在没有" in p_cup, p_cup[:60])
        p_none = ask_plan("有人捡到耳机吗")
        check("★ 没有就明说「现在没有」，并给出三条出路",
              "现在没有" in p_none and "寻物启事" in p_none and "挂失" in p_none)
        p_entry = ask_plan("我手机丢了")
        check("★ 只丢了东西（没问有没有人捡到）仍回入口文案，不查库",
              "这类事走**失物招领**页" in p_entry
              and "公告板上现在有" not in p_entry)
        check("前提：伞那条仍是 open、已解决那条确实在库里、保温杯那条未审核",
              any(x["id"] == umb_open and x["status"] == "open"
                  for x in c.get("/api/lostfound?status=open", headers=bob).json())
              and any(x["id"] == umb_closed
                      for x in c.get("/api/lostfound?status=closed", headers=bob).json())
              and any(x["id"] == cup_pending and x["reviewStatus"] == "pending"
                      for x in c.get("/api/lostfound/mine", headers=alice).json()))

        # ---- 搜索：三列都参与，且不越过「只含已审核」「status」这两道 ----
        def board(**qs) -> list:
            r = c.get("/api/lostfound", params=qs, headers=bob)
            assert r.status_code == 200, r.text
            return r.json()

        def ids(rows: list) -> set:
            return {x["id"] for x in rows}

        check("搜索命中标题（伞）", umb_open in ids(board(q="伞")))
        check("搜索命中地点（图书馆）", umb_open in ids(board(q="图书馆")))
        check("搜索命中描述（自习）", umb_open in ids(board(q="自习")))
        check("搜索不越过审核：未审核的保温杯搜不到",
              not any(x["title"] == "白色保温杯" for x in board(q="保温杯")))
        check("搜索受状态约束：已解决那条默认搜不到，含已解决才出",
              umb_closed not in ids(board(q="蓝格"))
              and umb_closed in ids(board(q="蓝格", status="all")))
        check("搜索与类型筛选叠加（同样搜伞，寻物里没有）",
              board(q="伞", kind="lost") == [])
        check("多词是「都要满足」（地点 + 物品同时中才算）",
              umb_open in ids(board(q="图书馆 伞"))
              and board(q="图书馆 杯") == [])
        check("★ 通配符按字面处理：搜 % 不会把全表倒出来", board(q="%") == [])

        # 抽取本身也钉一下：词表外的东西要能退到中心词（不影响上面的接口）。
        from services import lostfound_search as LS
        check("物品抽取：同义词一起搜（说「伞」，启事写「雨伞」也能中）",
              "雨伞" in LS.item_terms("有没有人捡到我的伞")[1][0])
        check("物品抽取：说不出物品名就不搜全表",
              LS.item_terms("有没有人捡到东西") == ("", []))
        check("物品抽取：生词退到中心词（折叠自行车 → 自行车）",
              ["自行车"] in LS.item_terms("有没有人捡到黑色折叠自行车")[1])

        # ---- 管理员不能发布（只审核）----
        r = c.post("/api/admin/lostfound", json={"kind": "found", "title": "管理员发的",
                                                 "place": "商德楼"}, headers=adm)
        check("★ 管理员发布接口已移除（405/404）", r.status_code in (404, 405), str(r.status_code))

        # ---- 图片 URL 校验 ----
        r = c.post("/api/lostfound", json={"kind": "lost", "title": "测试非法图",
                                           "place": "图书馆",
                                           "images": ["http://evil/x.jpg"]}, headers=alice)
        check("外链图片被拒", r.status_code == 400)
        r = c.post("/api/lostfound", json={"kind": "lost", "title": "测试路径穿越",
                                           "place": "图书馆",
                                           "images": ["/uploads/lostfound/../../x.jpg"]},
                   headers=alice)
        check("路径穿越被拒", r.status_code == 400)

        # ---- 删启事要连图片一起删 ----
        r = c.post("/api/lostfound/images",
                   files={"file": ("b.png", png, "image/png")}, headers=alice)
        img2 = r.json()["url"]
        r = c.post("/api/lostfound", json={"kind": "found", "title": "临时测试图",
                                           "place": "图书馆", "images": [img2]},
                   headers=alice)
        tmp_item = r.json()
        check("临时启事带图发布成功", r.status_code == 200)
        r = c.delete(f"/api/lostfound/{tmp_item['id']}", headers=alice)
        check("本人删掉启事", r.status_code == 200)
        check("★ 启事删了图片文件也没了", c.get(img2).status_code == 404)

        # ---- 认领申请单----
        #
        # 用户问：「失物招领只能本人和管理员看到联系方式，丢失的人该怎么
        # 联系捡到的人？」这一组钉的就是那条通道：
        #   申请人先交自己的联系方式 -> 发布者凭线索判断 -> 通过后双方互见。
        # 上一条断言（visible = ... or released）是它的安全边界。
        print("\n[4.5] 认领申请")
        from services.rate_limit import reset as rl_reset
        rl_reset()          # 上面 alice 已经发满 6 条/分钟，这里要重新计时
        c.patch(f"/api/lostfound/{item['id']}", json={"status": "open"}, headers=alice)

        r = c.post("/api/lostfound", json={"kind": "found", "title": "还没审核的一条",
                                           "place": "食堂"}, headers=alice)
        pending_id = r.json()["id"]
        r = c.post(f"/api/lostfound/{pending_id}/claims",
                   json={"message": "食堂门口的伞是我的", "contact": "wx:bob"},
                   headers=bob)
        check("★ 未审核的启事不能被认领（还没公开，能看到的只有本人）",
              r.status_code == 400, r.text[:80])

        r = c.post(f"/api/lostfound/{item['id']}/claims",
                   json={"message": "这是我自己发的", "contact": "wx:alice"},
                   headers=alice)
        check("自己发的不需要申请", r.status_code == 400, r.text[:80])

        r = c.post(f"/api/lostfound/{item['id']}/claims",
                   json={"message": "我的", "contact": "wx:bob"}, headers=bob)
        check("线索少于 4 字被拒（两字申请没法判断真假）", r.status_code == 400)
        r = c.post(f"/api/lostfound/{item['id']}/claims",
                   json={"message": "蓝色卡套，背面有小熊贴纸", "contact": ""}, headers=bob)
        check("不留联系方式被拒（否则发布者无法回他）", r.status_code == 400)

        r = c.post(f"/api/lostfound/{item['id']}/claims",
                   json={"message": "蓝色卡套，背面有小熊贴纸", "contact": "wx:bob"},
                   headers=bob)
        claim = r.json()
        claim_id = claim["id"]
        check("提交认领申请成功", r.status_code == 200 and claim["status"] == "applied",
              r.text[:100])
        check("申请人看得到自己填的联系方式", claim["contact"] == "wx:bob")
        check("★ 通过前拿不到发布者的联系方式", claim["ownerContact"] == "")

        r = c.post(f"/api/lostfound/{item['id']}/claims",
                   json={"message": "再说一遍", "contact": "wx:bob"}, headers=bob)
        check("★ 同一条不能申请两次", r.status_code == 409, r.text[:80])

        r = c.get("/api/lostfound", headers=bob)
        got = next(x for x in r.json() if x["id"] == item["id"])
        check("★ 公告板带出「我申请到哪一步」（myClaim）",
              got["myClaim"] == "applied", str(got["myClaim"]))
        check("★ 卡片上仍是「想认领」而不是一句死胡同 —— 联系方式还是空",
              got["contact"] == "" and got["contactVisible"] is False)
        check("旁观者拿不到「几人申请」", got["claimCount"] == 0)

        check("★ 申请人看不到申请名单（那是别人留下的联系方式）",
              c.get(f"/api/lostfound/{item['id']}/claims", headers=bob).status_code == 403)
        r = c.get(f"/api/lostfound/{item['id']}/claims", headers=alice)
        rows = r.json()
        check("发布者看得到名单（含申请人名字与联系方式）",
              r.status_code == 200 and len(rows) == 1
              and rows[0]["username"] == "lf_bob" and rows[0]["contact"] == "wx:bob",
              r.text[:120])
        check("名单标了 owner（前端据此画「通过 / 婉拒」）", rows[0]["owner"] is True)

        r = c.get("/api/lostfound/mine", headers=alice)
        check("★ 「我的发布」带出「N 人申请」",
              next(x for x in r.json() if x["id"] == item["id"])["claimCount"] == 1)

        check("申请人不能自己通过自己的申请",
              c.patch(f"/api/lostfound/claims/{claim_id}", json={"status": "accepted"},
                      headers=bob).status_code == 403)

        r = c.patch(f"/api/lostfound/claims/{claim_id}", json={"status": "accepted"},
                    headers=alice)
        check("发布者点通过", r.status_code == 200 and r.json()["status"] == "accepted")
        r = c.get("/api/lostfound", headers=alice)
        mine_row = next(x for x in r.json() if x["id"] == item["id"])
        check("★ 通过之后发布者侧 acceptedCount 单独计数（handled 不能只说总数）",
              mine_row["acceptedCount"] == 1 and mine_row["handledCount"] == 1,
              str((mine_row["acceptedCount"], mine_row["handledCount"])))
        r = c.get("/api/lostfound", headers=bob)
        got = next(x for x in r.json() if x["id"] == item["id"])
        check("★ 通过之后申请人拿到发布者的联系方式",
              got["contact"] == "wx:alice" and got["contactVisible"] is True,
              str(got["contact"]))
        check("状态同步成 accepted", got["myClaim"] == "accepted")
        r = c.get("/api/lostfound/my-claims", headers=bob)
        myc = r.json()
        check("★ 「我发出的认领」里带出 ownerContact",
              len(myc) == 1 and myc[0]["ownerContact"] == "wx:alice", r.text[:120])

        other = reg("lf_carol")
        got = next(x for x in c.get("/api/lostfound", headers=other).json()
                   if x["id"] == item["id"])
        check("★ 第三人依旧看不到联系方式（通过只对这一对人生效）",
              got["contact"] == "" and got["myClaim"] == "")

        check("★ 已通过的申请不能撤回（双方已经互见）",
              c.delete(f"/api/lostfound/claims/{claim_id}", headers=bob).status_code == 400)

        # 婉拒 -> 不能再申请
        rl_reset()
        r = c.post("/api/lostfound", json={"kind": "found", "title": "捡到一把雨伞",
                                           "place": "教学楼", "contact": "wx:alice"},
                   headers=alice)
        umb = r.json()["id"]
        c.patch(f"/api/admin/lostfound/{umb}/review", json={"review": "approved"}, headers=adm)
        r = c.post(f"/api/lostfound/{umb}/claims",
                   json={"message": "黑伞，伞骨断了一根", "contact": "wx:bob"}, headers=bob)
        umb_claim = r.json()["id"]
        c.patch(f"/api/lostfound/claims/{umb_claim}", json={"status": "rejected"},
                headers=alice)
        r = c.post(f"/api/lostfound/{umb}/claims",
                   json={"message": "真的是我的那把", "contact": "wx:bob"}, headers=bob)
        check("★ 被婉拒后不能再申请同一条（防反复骚扰）", r.status_code == 409, r.text[:80])
        mine_row = next(x for x in c.get("/api/lostfound", headers=alice).json()
                        if x["id"] == umb)
        check("★ 只有婉拒时 acceptedCount 是 0（不能把婉拒算成通过）",
              mine_row["acceptedCount"] == 0 and mine_row["handledCount"] == 1,
              str((mine_row["acceptedCount"], mine_row["handledCount"])))

        # 撤回 -> 可以重新申请
        rl_reset()
        r = c.post("/api/lostfound", json={"kind": "found", "title": "捡到一个充电宝",
                                           "place": "图书馆", "contact": "wx:alice"},
                   headers=alice)
        pb = r.json()["id"]
        c.patch(f"/api/admin/lostfound/{pb}/review", json={"review": "approved"}, headers=adm)
        r = c.post(f"/api/lostfound/{pb}/claims",
                   json={"message": "白色小米充电宝", "contact": "wx:bob"}, headers=bob)
        pb_claim = r.json()["id"]
        check("撤回自己的申请",
              c.delete(f"/api/lostfound/claims/{pb_claim}", headers=bob).status_code == 200)
        check("撤回之后可以重新申请",
              c.post(f"/api/lostfound/{pb}/claims",
                     json={"message": "白色小米充电宝，外壳有划痕", "contact": "wx:bob"},
                     headers=bob).status_code == 200)

        # 删启事要把申请一起带走（SQLite 默认不级联）
        c.delete(f"/api/lostfound/{pb}", headers=alice)
        check("★ 删启事后申请不留孤儿（否则永远等不到确认）",
              all(x["itemId"] != pb
                  for x in c.get("/api/lostfound/my-claims", headers=bob).json()))

        r = c.get(f"/api/admin/lostfound/{item['id']}/claims", headers=adm)
        check("管理员能看申请名单（处理纠纷用）", r.status_code == 200 and len(r.json()) == 1)
        check("★ 管理员只读：普通用户进不去管理端名单",
              c.get(f"/api/admin/lostfound/{item['id']}/claims",
                    headers=bob).status_code == 403)
        check("未登录不能申请",
              c.post(f"/api/lostfound/{item['id']}/claims",
                     json={"message": "x", "contact": "y"}).status_code == 401)

        # `_claims_of` 不带 for_user 时返回的是 {"applied": n, "handled": m}
        #    整个 dict，管理列表却直接把它丢给 claim_count → int(dict) TypeError。
        #    之前跑到这里时那条启事还没人申请；一旦有申请，管理列表整页 500
        #    （角标也跟着消失）。
        r = c.get("/api/admin/lostfound?status=all&review=all", headers=adm)
        rows = r.json() if r.status_code == 200 else []
        hit = next((x for x in rows if x["id"] == item["id"]), None)
        check("★★ 管理列表里有「有人认领」的启事时仍是 200（int(dict) 会整页 500）",
              r.status_code == 200 and hit is not None
              and isinstance(hit.get("claimCount"), int)
              and (hit["claimCount"] + hit.get("handledCount", 0)) >= 1,
              f"{r.status_code} {r.text[:80]}")

        # ---- 后台不提供账号管理：这些接口应当不存在 ----
        check("★ /api/admin/users 已不存在（404，不是 403）",
              c.get("/api/admin/users", headers=adm).status_code == 404)

        # ---- 注销：启事与图片都要一起清（走用户自己的注销，不再由管理员代删）----
        # httpx 的 delete() 不吃 json 参数，注销要带 body，用 request()
        r = c.request("DELETE", "/api/auth/account",
                      json={"password": "pass12345"}, headers=alice)
        rep = r.json()
        check("注销后报告里有 lost_items 的删除行数",
              r.status_code == 200 and rep["deleted"].get("lost_items") >= 1,
              str(rep.get("deleted")))
        check("注销后公告板上那条也没了",
              all(x["id"] != item["id"]
                  for x in c.get("/api/admin/lostfound?status=all&review=all",
                                 headers=adm).json()))
        check("★ 注销后这个账号的图片文件也清掉了",
              c.get(img_url).status_code == 404)
        check("注销后账号登不进去",
              c.post("/api/auth/login", json={"username": "lf_alice",
                                              "password": "pass12345"}).status_code == 401)

        # ---- 限流：公告板不是聊天框 ----
        from services.rate_limit import reset as rl_reset
        rl_reset()
        codes = []
        for i in range(8):
            codes.append(c.post("/api/lostfound", json={"kind": "found",
                                                        "title": f"测试启事{i}",
                                                        "place": "图书馆"},
                                headers=bob).status_code)
        check("连续发布会被限流（6 条/分钟后 429）",
              codes.count(200) == 6 and 429 in codes, str(codes))

        # ---- 识图：坏 URL 不该 5xx（这是「省打字」的功能，失败也得能继续发）----
        r = c.post("/api/lostfound/recognize",
                   json={"url": "/uploads/lostfound/" + "0" * 32 + ".jpg"},
                   headers=bob)
        check("识图遇到不存在的图：200 + ok=false，不是 5xx",
              r.status_code == 200 and r.json()["ok"] is False and bool(r.json()["reason"]),
              r.text[:80])

    # ---------------- AI 识图 ----------------
    print("\n[5] AI 识图（只用免费模型 + 宁缺毋滥）")
    import asyncio
    import io as _io

    from config import settings as cfg
    from services import lostfound_vision as lf

    vis_src = read(BACKEND / "services" / "lostfound_vision.py")

    # ① 模型链：配置里即使写付费模型，也必须落到免费的 flash 上
    old_model = cfg.GLM_VISION_MODEL
    try:
        cfg.GLM_VISION_MODEL = "glm-4v"
        chain_paid = lf._vision_models()
        cfg.GLM_VISION_MODEL = "glm-4v-plus"
        chain_plus = lf._vision_models()
        cfg.GLM_VISION_MODEL = "glm-4v-flash"
        chain_free = lf._vision_models()
    finally:
        cfg.GLM_VISION_MODEL = old_model
    check("★ 配置写 glm-4v 也只剩免费 flash（用户：不要切付费模型）",
          chain_paid == ("glm-4v-flash",), str(chain_paid))
    check("配置写 glm-4v-plus 同样被挡掉", chain_plus == ("glm-4v-flash",), str(chain_plus))
    check("配置就是 flash 时原样用它", chain_free == ("glm-4v-flash",), str(chain_free))

    # ①b 课表识图走的是 glm_vision 的**默认链**（vision.py 没传 models）。
    #    那条链若补上 glm-4v / glm-4v-plus，flash 一失败就会静默切付费。
    #    所以只留 flash，这条守卫防止再被加回来。
    from services import glm as _glm
    check("★ glm_vision 的默认链只有免费 flash（课表识图也不许切付费）",
          tuple(_glm.FREE_VISION_MODELS) == ("glm-4v-flash",), str(_glm.FREE_VISION_MODELS))
    glm_src = read(BACKEND / "services" / "glm.py")
    check("★ glm.py 里没有把付费模型写进候选链",
          '"glm-4v"' not in glm_src and '"glm-4v-plus"' not in glm_src)
    check("★ 识图请求带 temperature=0（同一张图不能每次换个说法）",
          "temperature=0.0" in vis_src)

    # ② 送模型前压缩 + 转正（可选依赖：没有 Pillow 就跳过这组）
    try:
        from PIL import Image

        im = Image.new("RGB", (3000, 2000), (10, 20, 30))
        ex = im.getexif()
        ex[274] = 6                      # 手机竖拍常见的 orientation=6
        buf = _io.BytesIO()
        im.save(buf, "JPEG", exif=ex)
        out = Image.open(_io.BytesIO(lf._prepare(buf.getvalue())))
        check("★ 长边压到 1024，并按 EXIF 转成竖图",
              max(out.size) == 1024 and out.size[0] < out.size[1], str(out.size))
        small = lf._prepare(buf.getvalue())
        check("压缩后体积明显变小（同一张图 3000px→1024px）",
              len(small) < len(buf.getvalue()), f"{len(buf.getvalue())} → {len(small)}")
    except ImportError:                  # CI 上可能没装 Pillow：预处理是可选的
        check("（环境里没有 Pillow，跳过压缩断言）", True)

    # ③ 输出清洗：宁缺毋滥
    rej_flag = lf._clean({"item": False, "kind": "", "title": "一张课桌", "detail": ""})
    check("模型说 item=false 就整个拒掉", rej_flag["ok"] is False)
    rej_other = lf._clean({"item": True, "kind": "其他", "title": "", "detail": ""})
    check("★ kind=其他 不会被当成标题印出来（用户会看到「其他」两个字）",
          rej_other["ok"] is False)
    kind_only = lf._clean({"item": True, "kind": "雨伞", "title": "", "detail": ""})
    check("只有类别时用类别名补位", kind_only.get("title") == "雨伞", str(kind_only))
    rej_scene = lf._clean({"item": True, "kind": "雨伞", "title": "教室", "detail": ""})
    check("标题是场所（教室）也当没认出来", rej_scene["ok"] is False)
    dup = lf._clean({"item": True, "kind": "雨伞", "title": "一把黑伞",
                     "detail": "一把黑伞，伞面有磨损"})
    check("描述开头重复标题时削掉", dup["detail"] == "伞面有磨损", dup["detail"])
    pii = lf._clean({"item": True, "kind": "校园卡", "title": "一张校园卡",
                     "detail": "学号 20230123456 姓名：张三"})
    check("★ 学号这类长数字与「姓名：」被抹掉",
          "2023" not in pii["detail"] and "张三" not in pii["detail"], pii["detail"])

    # ②.5 按 71 张网图测评补的三道（每条都对着一个真实错例）
    scr = lf._clean({"scene": "微信聊天界面", "item": True, "kind": "手机",
                     "title": "黑色智能手机", "detail": "黑色外壳，无明显标记"})
    check("★ scene 自己说是聊天/界面时，填了「手机」也当截图拒掉（假聊天生成器那张）",
          scr["ok"] is False, str(scr))
    dull = lf._clean({"item": True, "kind": "书包", "title": "蓝色书包",
                      "detail": "蓝色，布料材质，无明显标记"})
    check("描述里的「无明显标记」被删掉（占字数、对认领无用）",
          dull["detail"] == "蓝色，布料材质", dull["detail"])
    chair = lf._clean({"item": True, "kind": "书包", "title": "蓝色书包",
                       "detail": "蓝色，有靠背和四条腿"})
    check("★ 类别像包、描述又说靠背/四条腿 → 当椅子拒掉（成排课桌椅那次误报）",
          chair["ok"] is False, str(chair))
    check("★ 类别表里有自行车（校园最常见失物之一，原来只能靠标题碰）",
          "自行车" in lf.KINDS)
    check("空字节不抛异常，返回 ok=false",
          asyncio.run(lf.recognize_bytes(b""))["ok"] is False)

    # ④ 提示词长什么样（这轮的四件事都写进去了）
    check("提示词要 item 布尔 + 封闭词表 + 先描述场景",
          '"item": true 或 false' in vis_src and '"scene"' in vis_src
          and "KINDS" in vis_src and "校园卡" in vis_src)
    check("提示词明确禁止抄录证件信息",
          "身份证号" in vis_src and "二维码" in vis_src)
    check("★ 提示词把 家具 / 白底实物图 / 屏幕内容 三件事分开写清楚了",
          "家具" in vis_src and "白底商品图" in vis_src and "屏幕内容" in vis_src)

    # ---------------- 自动匹配 ----------------
    print("\n[6] 自动匹配：我丢的和别人捡到的对起来")
    import datetime as _dt

    from services import lostfound_match as M

    # 类别抽取：同一把伞，两个人描述用词几乎不会重合，但「伞」一定会出现
    for text, want in [("黑色长柄伞", "伞"), ("保温杯忘在图书馆", "杯"),
                       ("校园卡丢了", "卡"), ("AirPods 掉了一只", "耳机"),
                       ("自行车停错地方", "车"), ("计算器", "计算器")]:
        check(f"类别：{text} -> {want}", M.cat_of(text) == want, M.cat_of(text))
    # 「笔记本」既是纸本子也是笔记本电脑 —— 猜错方向比认不出更糟，所以不认
    check("★「笔记本」不猜类别（纸本子 / 电脑都是它）",
          M.cat_of("笔记本落在教室") == "", M.cat_of("笔记本落在教室"))
    check("「书包」算包，不算书", M.cat_of("书包丢了") == "包", M.cat_of("书包丢了"))

    # 地名主干：「图书馆三楼」「图书馆 3 楼」在匹配上是同一个地方
    check("地名去楼层", M.place_core("图书馆三楼") == "图书馆", M.place_core("图书馆三楼"))
    check("地名去「3 楼」写法", M.place_core("图书馆 3 楼") == "图书馆",
          M.place_core("图书馆 3 楼"))
    check("地名去「门口」", M.place_core("东区食堂门口") == "东区食堂",
          M.place_core("东区食堂门口"))

    # 主色分档（前端送 RGB 三数，分档规则留在后端一处）
    check("纯黑 -> 黑", M.tone_of_rgb(20, 20, 22) == "黑", M.tone_of_rgb(20, 20, 22))
    check("近白 -> 白", M.tone_of_rgb(240, 240, 238) == "白", M.tone_of_rgb(240, 240, 238))
    check("中灰 -> 灰", M.tone_of_rgb(128, 128, 130) == "灰", M.tone_of_rgb(128, 128, 130))
    check("深蓝 -> 蓝", M.tone_of_rgb(40, 70, 160) == "蓝", M.tone_of_rgb(40, 70, 160))
    check("★ 非法 RGB 串当成没给", M.parse_rgb("99999,0,0") == ()
          and M.parse_rgb("abc") == () and M.parse_rgb("") == ())

    class _It:
        """给纯函数用的小壳子：只要 find_matches 读的那几个字段。"""

        def __init__(self, i, kind, title, detail, place, hours_ago):
            self.id, self.kind, self.title = i, kind, title
            self.detail, self.place, self.cat, self.tone = detail, place, "", ""
            self.created_at = _dt.datetime.utcnow() - _dt.timedelta(hours=hours_ago)

    target = _It(1, "lost", "黑色长柄伞", "伞柄有个小划痕", "图书馆三楼", 20)
    same = _It(2, "found", "捡到一把黑伞", "长柄的，放在图书馆三楼", "图书馆", 14)
    cue = _It(3, "found", "捡到一个保温杯", "白色，杯身有贴纸", "图书馆三楼", 10)
    s_same, why_same = M.score(target, same, with_reason=True)
    s_cue, _ = M.score(target, cue, with_reason=True)
    check("★ 同一把伞要明显高于另一个东西", s_same > s_cue and s_same >= 0.5,
          f"{s_same:.2f} vs {s_cue:.2f}")
    check("匹配理由是人话（类别 / 地点 / 时间）",
          any("伞" in r for r in why_same) and any("图书馆" in r for r in why_same),
          str(why_same))

    # 最容易「乱推」的一种情况：同一栋楼、同一天，但东西完全不同。
    #   地点 0.20 + 时间 0.10 = 0.30 正好压线 —— 所以证据门必须有。
    far = _It(4, "found", "捡到一副眼镜", "黑框", "图书馆三楼", 18)
    check("★ 同地点同一天但不是同类：不算匹配",
          M.score(target, far)[0] == 0.0, str(M.score(target, far)[0]))
    check("地点时间只是加分项，凑不出匹配",
          not M.find_matches([far], target), str(M.find_matches([far], target)))

    # 已解决的、未审核的、同 kind 的都不该进来（由查询过滤，这里验组合逻辑）
    hits = M.find_matches([same, cue, far], target, limit=5)
    check("真匹配排第一", hits and hits[0][0].id == 2, str([h[0].id for h in hits]))
    check("无关的一条不在结果里", all(h[0].id != 4 for h in hits), str([h[0].id for h in hits]))
    check("同 kind 不互相匹配（丢了的不该和丢了的对上）",
          not M.find_matches([_It(5, "lost", "黑色长柄伞", "同款", "图书馆", 10)], target))

    # 整屏角标：一次算完，给「可能匹配 N」
    bh = M.best_hits([target, same, cue], limit=3)
    check("整屏角标算出条数", bh.get(1, (0, 0))[1] >= 1, str(bh))

    # ---- 真接口：发两条 -> 审核 -> 列表角标 + /matches ----
    with TestClient(app) as c:
        def reg2(name: str) -> dict:
            r = c.post("/api/auth/register", json={"username": name, "password": "pass12345"})
            assert r.status_code == 200, r.text
            return {"X-Campus-Token": r.json()["access_token"]}

        ua, ub = reg2("lf_m_alice"), reg2("lf_m_bob")
        lost = c.post("/api/lostfound", headers=ua, json={
            "kind": "lost", "title": "黑色长柄伞", "detail": "伞柄有划痕",
            "place": "图书馆三楼", "contact": "wx-a"}).json()
        found = c.post("/api/lostfound", headers=ub, json={
            "kind": "found", "title": "捡到一把黑伞", "detail": "长柄，在三楼座位上",
            "place": "图书馆", "contact": "wx-b", "color": "20,20,22"}).json()
        # 审核由管理员做（真实流程）
        for it in (lost, found):
            r = c.patch(f"/api/admin/lostfound/{it['id']}/review",
                        json={"review": "approved"}, headers=adm)
            check(f"审核通过 #{it['id']}", r.status_code == 200, r.text[:80])

        rows = c.get("/api/lostfound", headers=ua).json()
        row_lost = next((x for x in rows if x["id"] == lost["id"]), None)
        check("★ 公告板卡片带「可能匹配 N」",
              bool(row_lost) and row_lost["matchCount"] >= 1, str(row_lost and row_lost["matchCount"]))

        ms = c.get(f"/api/lostfound/{lost['id']}/matches", headers=ua).json()
        check("匹配接口给出对侧那条", bool(ms) and ms[0]["id"] == found["id"], str(ms)[:120])
        check("匹配结果带理由", bool(ms) and bool(ms[0]["reasons"]), str(ms)[:120])
        check("★ 理由里说出了类别（发布时算的 cat 真的用上了）",
              bool(ms) and any("伞" in r for r in ms[0]["reasons"]),
              str(ms[0]["reasons"] if ms else ""))
        check("分数是个合理的数", bool(ms) and 0.3 <= ms[0]["score"] <= 1.0,
              str(ms[0]["score"] if ms else ""))

        # 别人的未审核启事不该被匹配接口吐出来
        pend = c.post("/api/lostfound", headers=ub, json={
            "kind": "found", "title": "捡到一把黑伞", "place": "图书馆"}).json()
        check("未审核的启事不参与匹配",
              all(m["id"] != pend["id"] for m in
                  c.get(f"/api/lostfound/{lost['id']}/matches", headers=ua).json()))
        check("别人查未审核启事的匹配：404",
              c.get(f"/api/lostfound/{pend['id']}/matches", headers=ua).status_code == 404)
        check("本人能查自己未审核那条的匹配（刚发完就想看）",
              c.get(f"/api/lostfound/{pend['id']}/matches", headers=ub).status_code == 200)

    # ---- 前端契约：入口与文案 ----
    lf_html = (FRONTEND / "lostfound.html").read_text(encoding="utf-8")
    lf_js = (FRONTEND / "js" / "lostfound.js").read_text(encoding="utf-8")
    css = (FRONTEND / "css" / "style.css").read_text(encoding="utf-8")
    check("发布板块有「可能相关的启事」容器", 'id="lf-match"' in lf_html)
    check("★ 发布成功后立刻拉匹配（闭环最后一段）",
          "lfShowPostedMatches(created.id)" in lf_js)
    check("公告板卡片显示「可能匹配」角标", "lf-badge-match" in lf_js and "可能匹配" in lf_js)
    check("详情小窗里也有「可能相关」", 'id="lf-dlg-match"' in lf_js)
    check("★ 主色在前端取（服务端 Pillow 是可选依赖）",
          "lfCenterColor" in lf_js and "getImageData" in lf_js)
    check("匹配理由渲染成标签", "lf-why-tag" in lf_js and ".lf-why-tag" in css)
    check("失败不报错（匹配是加分项）", "lf-match-empty" in lf_js and ".lf-match-empty" in css)

    # ---------------- 公告板「拍一张」 ----------------
    print("\n[8] 公告板拍一张（识别与匹配一次返回）")
    from unittest.mock import patch as _patch

    from services import lostfound_vision as _lfv

    check("公告板顶上有拍图入口（按钮 + 隐藏的 file input + 结果容器）",
          all(f'id="lf-scan-{x}"' in lf_html for x in ("pick", "input", "out")))
    check("★ 拍图入口在公告板板块里、搜索框之后（先搜已知的词，再给不会描述的人）",
          lf_html.index('id="lf-panel-board"') < lf_html.index('class="lf-filters"')
          < lf_html.index('class="lf-scan"') < lf_html.index('id="lf-count"'))
    check("按钮带相机图标（icons.js 里有 camera）",
          'data-icon="camera"' in lf_html
          and "camera: `" in read(FRONTEND / "js" / "icons.js"))
    check("★ 一次请求同时要识别与匹配（不多等一次往返）",
          '"/lostfound/look"' in lf_js and "r.matches" in lf_js)
    check("★ 识别结果只填空着的标题 / 补充（不覆盖用户写的）",
          "!titleEl.value.trim() && lfScan.title" in lf_js
          and "!detailEl.value.trim() && lfScan.detail" in lf_js)
    check("「按这个发一条」把图带进发布表单并切板块",
          "lfImages.push({ file: img.file" in lf_js and 'setTab("post")' in lf_js)
    check("匹配项可点开详情小窗",
          'data-hit="${x.id}"' in lf_js and "openDetail(x)" in lf_js)
    check("认不出来时给「直接发一条」的出路",
          'data-scan="post"' in lf_js and "直接发一条" in lf_js)
    check("换一张图时旧图不挂着（先 revoke 再换）",
          "URL.revokeObjectURL(lfScanImg.localUrl)" in lf_js)

    with TestClient(app) as c:
        def reg3(name: str) -> dict:
            r = c.post("/api/auth/register",
                       json={"username": name, "password": "pass12345"})
            assert r.status_code == 200, r.text
            return {"X-Campus-Token": r.json()["access_token"]}

        su = reg3("lf_scan_u")
        adm3 = {"X-Campus-Token": c.post(
            "/api/auth/login", json={"username": "admin", "password": "zrc666"}
        ).json()["access_token"]}

        png2 = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        img3 = c.post("/api/lostfound/images", headers=su,
                      files={"file": ("s.png", png2, "image/png")}).json()["url"]

        # 公告板里先有一条已审核的拾获启事，供匹配
        picked = c.post("/api/lostfound", headers=su, json={
            "kind": "found", "title": "捡到一把黑色折叠伞", "place": "图书馆三楼",
        }).json()["id"]
        c.patch(f"/api/admin/lostfound/{picked}/review", json={"review": "approved"},
                headers=adm3)
        mine_before = len(c.get("/api/lostfound/mine", headers=su).json())

        async def fake_ok(_url: str) -> dict:
            return {"ok": True, "title": "黑色雨伞", "detail": "黑色，伞骨为金属材质"}

        with _patch.object(_lfv, "recognize", fake_ok):
            r = c.post("/api/lostfound/look", headers=su,
                       json={"url": img3, "color": "30,30,34"})
        d = r.json() if r.status_code == 200 else {}
        check("识图 + 匹配一次返回", r.status_code == 200 and d.get("ok") is True, r.text[:100])
        check("返回标题与外观描述",
              d.get("title") == "黑色雨伞" and "伞骨" in d.get("detail", ""), str(d)[:120])
        check("★ 匹配到公告板里那条（两侧都算，不要求先选丢了还是捡到）",
              any(m["id"] == picked for m in d.get("matches", [])),
              str([(m["id"], m["title"]) for m in d.get("matches", [])])[:120])
        check("匹配带分数与人话理由",
              all(0 < m["score"] <= 1 and m["reasons"] for m in d.get("matches", [])),
              str(d.get("matches", []))[:140])
        check("★ 只看不发：不往库里写启事",
              len(c.get("/api/lostfound/mine", headers=su).json()) == mine_before)

        async def fake_no(_url: str) -> dict:
            return {"ok": False, "reason": "图里没看出明显的物品，自己写一下也行"}

        with _patch.object(_lfv, "recognize", fake_no):
            r = c.post("/api/lostfound/look", headers=su, json={"url": img3})
        check("认不出来也是 200（不是 5xx），matches 为空",
              r.status_code == 200 and r.json()["ok"] is False
              and r.json()["matches"] == [], r.text[:100])
        check("未登录不能拍图",
              c.post("/api/lostfound/look", json={"url": img3}).status_code == 401)

    # ---------------- [9] 改自己发的启事 ----------------
    print("\n[9] 改自己发的启事")
    with TestClient(app) as c:
        def reg9(name: str) -> dict:
            r = c.post("/api/auth/register",
                       json={"username": name, "password": "pass12345"})
            assert r.status_code == 200, r.text
            return {"X-Campus-Token": r.json()["access_token"]}

        adm9 = {"X-Campus-Token": c.post(
            "/api/auth/login", json={"username": "admin", "password": "zrc666"}
        ).json()["access_token"]}
        owner, other = reg9("lf_edit_owner"), reg9("lf_edit_other")
        base = {"kind": "lost", "title": "丢了一个黑色钱包", "detail": "内有校园卡",
                "place": "一教 101", "contact": "wx-owner"}
        made = c.post("/api/lostfound", headers=owner, json=base).json()
        iid = made["id"]

        r = c.put(f"/api/lostfound/{iid}", headers=other,
                  json={**base, "title": "这条不是你的"})
        check("别人改不了（403）", r.status_code == 403, r.text[:80])

        r = c.put(f"/api/lostfound/{iid}", headers=owner,
                  json={**base, "detail": "内有校园卡和现金"})
        check("本人能改，返回新内容",
              r.status_code == 200 and r.json()["detail"] == "内有校园卡和现金", r.text[:80])
        check("没审核过的改完还是未审核", r.json()["reviewStatus"] == "pending")

        c.patch(f"/api/admin/lostfound/{iid}/review", headers=adm9,
                json={"review": "approved"})
        r = c.put(f"/api/lostfound/{iid}", headers=owner,
                  json={**base, "detail": "内有校园卡和现金", "place": "一教 305"})
        check("★ 已审核的改了内容要重新审核（否则先发正经的、过审再改成广告）",
              r.json()["reviewStatus"] == "pending", r.text[:80])

        # 只改联系方式：公告板上一个字都不变，不该把这条撤下来重审
        c.patch(f"/api/admin/lostfound/{iid}/review", headers=adm9,
                json={"review": "approved"})
        now = c.get("/api/lostfound/mine", headers=owner).json()
        cur = next(x for x in now if x["id"] == iid)
        r = c.put(f"/api/lostfound/{iid}", headers=owner,
                  json={**base, "detail": cur["detail"], "place": cur["place"],
                        "contact": "wx-new"})
        check("★ 只改联系方式不重新审核", r.json()["reviewStatus"] == "approved", r.text[:80])
        check("联系方式确实换了", r.json()["contact"] == "wx-new")

        c.patch(f"/api/lostfound/{iid}", headers=owner, json={"status": "closed"})
        r = c.put(f"/api/lostfound/{iid}", headers=owner,
                  json={**base, "title": "丢了一个黑色短钱包"})
        check("已解决的改了内容，仍是已解决（改内容不代表找到了）",
              r.json()["status"] == "closed", r.text[:80])

        r = c.put(f"/api/lostfound/{iid}", headers=owner, json={**base, "place": ""})
        check("改的时候照样校验地点", r.status_code == 400 and "地点" in r.text, r.text[:80])
        r = c.put(f"/api/lostfound/{iid}", headers=owner, json={**base, "title": "a"})
        check("改的时候照样校验标题", r.status_code == 400, r.text[:80])
        r = c.put("/api/lostfound/999999", headers=owner, json=base)
        check("改不存在的条目是 404", r.status_code == 404)
        check("未登录不能改",
              c.put(f"/api/lostfound/{iid}", json=base).status_code == 401)

    # 前端：编辑走同一张表单，别又长出一个只有三个字段的小窗
    check("★ 编辑复用发布表单（不是另开一个弹窗）",
          "function startEdit(" in lf_js and "lfEditing" in lf_js
          and 'method: "PUT"' in lf_js)
    check("「我的发布」和公告板卡片上都有编辑入口",
          lf_js.count('data-act="edit"') >= 2)
    check("详情小窗里发布者也能改（不用关掉再往下找）",
          'data-act="dlg-edit"' in lf_js and "onOwnerClick" in lf_js)
    check("改的时候有「不改了」可退",
          "lf-cancel-edit" in lf_html and "cancelEdit" in lf_js)
    check("编辑态按「保存修改」提交、退出后回到「发到公告板」",
          'textContent = "保存修改"' in lf_js and 'textContent = "发到公告板"' in lf_js)
    check("★ 改已有启事时不提供「重新识别」（会把改好的字盖掉）",
          "lfEditing > 0 ||" in lf_js)
    check("旧图换掉后文件一起删（不留孤儿图）",
          "gone = [u for u in old_imgs if u not in imgs]" in lf_src
          or "delete_urls(gone)" in lf_src)

    # 列表与图片选择：两条都关乎「看不见的东西」
    check("★ 公告板能翻页（上一页 / 3 / 45 / 下一页）",
          "LF_PAGE_SIZE" in lf_js and "renderPager" in lf_js and ".lf-pager" in css)
    check("★ 中间那个页码能点开自己输（几十页时不用一页页按）",
          "lfOpenPageInput" in lf_js and "lf-pg-input" in lf_js)
    check("换搜索词 / 换筛选 / 清空搜索都回第 1 页（否则搜出 3 条却停在第 5 页）",
          lf_js.count("lfPage = 1") >= 3)
    check("★ 总数走响应头 X-Total-Count，body 仍是数组（不牵动别的调用方）",
          "X-Total-Count" in lf_src and "meta: true" in lf_js)
    check("当前页比总页数还大时自动退回最后一页",
          "if (!lfRows.length && lfPage > last)" in lf_js)
    check("★ 照片换成看得懂的按钮，原生 file 控件收进 sr-only",
          'id="lf-image-pick"' in lf_html and "lf-file-input" in lf_html
          and ".field .lf-file-input" in css)
    check("放满 3 张时按钮置灰并说明（不是突然消失）",
          "pick.disabled = n >= 3" in lf_js and "已经 3 张了" in lf_js)

    # ---------------- 收尾 ----------------
    try:
        _TMP_DB.unlink()
    except OSError:
        pass

    print()
    print(f"结论：{passed} 通过，{len(failed)} 失败")
    if failed:
        for f in failed:
            print("  失败：", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
