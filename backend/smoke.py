"""使用独立数据库、本机随机端口与全新浏览器上下文演练。"""

import os
import secrets
import socket
import tempfile
import threading
import time
from pathlib import Path
from zipfile import ZipFile

import uvicorn
from playwright.sync_api import expect, sync_playwright

from app.ingest import HEADER
from app.main import ROOT, create_app


def exercise(page, output):
    def click(name):
        page.get_by_role("button", name=name, exact=True).click()

    def fill(label, value):
        page.get_by_label(label, exact=True).fill(value)

    def move(status, reason):
        page.get_by_label("下一状态").select_option(label=status)
        fill("变更理由", reason)
        click("确认变更")
        expect(page.locator("main h2").first).to_contain_text(status)

    def note(kind, text):
        page.get_by_label("记录类型").select_option(label=kind)
        fill("调查内容", text)
        click("保存记录")
        expect(page.get_by_label("调查内容")).to_have_value("")

    def capture(name):
        page.wait_for_timeout(400)
        assert page.locator("body").evaluate("e=>e.scrollWidth <= window.innerWidth")
        page.screenshot(path=output / (name + ".png"), full_page=True)

    capture("start")
    click("登录与下载")
    click("导入并校验")
    expect(page.get_by_role("button", name="应用 18 条", exact=True)).to_be_visible()
    click("分析")
    page.get_by_label("选择 R01 #1").check()
    page.get_by_label("选择 R02 #2").check()
    capture("alerts")
    fill("案件标题", "集中登录失败与视频下载请求调查")
    fill("关联依据", "同一地址出现成功登录，后续有同账号下载请求，需补充会话证据")
    click("建立案件")
    expect(page.get_by_text("证据时间线 · 10 条")).to_be_visible()
    page.get_by_role("button", name="09:04:00", exact=False).click()
    note("证据缺口", "缺少网关响应、传输结束记录和业务授权")
    move("待补证", "申请核对业务工单")
    capture("case")
    click("预览报告")
    with page.expect_download() as download:
        click("导出 Markdown")
    dest = output / "IR-001.md"
    download.value.save_as(dest)
    report = dest.read_text(encoding="utf8")
    assert (
        "待补证" in report and "4 次下载请求" in report and "192.0.2.10" not in report
    )
    page.reload()
    click("案件工作台")
    expect(page.locator("main h2").first).to_contain_text("待补证")
    note("结论", "无法确认未授权访问，已记录证据缺口")
    move("待复核", "请复核证据范围")

    note("复核", "已核对原始事件，结论保留不确定性")
    move("已关闭", "复核完成，保留记录")
    click("日志导入")
    click("批准归档")
    click("导入并校验")
    click("分析")
    expect(page.locator("section h2").first).to_contain_text("#4")
    fill("研判依据", "已核对 DEMO-42 范围与时间")
    click("确认正常")
    expect(page.locator("tbody")).to_contain_text("正常业务")
    page.set_viewport_size({"width": 390, "height": 844})
    capture("mobile")
    page.set_viewport_size({"width": 1440, "height": 940})
    click("日志导入")
    click("① 应用样例")
    click("导入并校验")
    expect(page.get_by_role("button", name="应用 7 条", exact=True)).to_be_visible()
    click("② Nginx 样例")
    click("导入并校验")
    expect(page.get_by_text("req-501", exact=True)).to_be_visible()
    click("校验副本")
    expect(page.get_by_text("副本摘要一致", exact=True)).to_be_visible()
    fill("HTTP 状态码", "502")
    click("查询")
    expect(page.get_by_text("req-501", exact=True)).not_to_be_visible()
    expect(page.get_by_text("req-503", exact=True)).to_be_visible()
    # Reproduce a slow detail response after the list is already interactive.
    pending_details = []
    page.route("**/api/alerts/5", pending_details.append, times=1)
    page.locator("tr").filter(has_text="gateway-demo · Nginx").get_by_role(
        "button", name="分析"
    ).click()
    page.get_by_label("选择 R02 #5").check()
    fill("案件标题", "网关与应用日志核对")
    link_reason = "复核响应状态与传输依据"
    fill("关联依据", link_reason)
    pending_details.pop().continue_()
    expect(page.get_by_role("heading", name="单条研判 · #5")).to_be_visible()
    expect(page.get_by_label("关联依据")).to_have_value(link_reason)
    click("#3 · R03 文件完整性异常")
    expect(page.get_by_role("heading", name="单条研判 · #3")).to_be_visible()
    expect(page.get_by_label("关联依据")).to_have_value(link_reason)
    click("建立案件")
    expect(page.get_by_role("heading", name="案件工作台", exact=True)).to_be_visible()
    page.get_by_role("button", name="09:00:20", exact=False).click()
    expect(page.locator(".gateway")).to_contain_text("HTTP 502")
    expect(page.locator(".gateway")).to_contain_text("请求级匹配")
    page.locator(".el-message").last.wait_for(state="hidden", timeout=8000)
    expect(page.locator(".gateway")).to_contain_text("HTTP 502")
    capture("gateway")
    page.get_by_role("button", name="09:00:30", exact=False).click()
    expect(page.locator(".gateway-row")).to_have_count(2)
    expect(page.locator(".gateway")).to_contain_text("候选")
    note("证据缺口", "共享出口的两条网关候选无法确认接收人")
    click("预览报告")
    with page.expect_download() as exported:
        click("导出 Markdown")
    report_path = output / "IR-gateway.md"
    exported.value.save_as(report_path)
    report = report_path.read_text(encoding="utf8")
    assert "部分内容" in report and "502" in report and "req-501" not in report
    exercise_linux(page, output)
    exercise_windows(page, output)


def exercise_linux(page, output):
    def click(name):
        page.get_by_role("button", name=name, exact=True).click()

    click("日志导入")
    click("SSH 认证")
    click("导入并校验")
    expect(
        page.get_by_role("button", name="Linux SSH 9 条", exact=True)
    ).to_be_visible()
    page.get_by_label("SSH 主机筛选").fill("bastion-b")
    click("查询")
    expect(
        page.get_by_role("button", name="Linux SSH 2 条", exact=True)
    ).to_be_visible()
    page.locator("tr").filter(has_text="linux-demo · Linux SSH").get_by_role(
        "button", name="分析"
    ).click()
    page.get_by_label("选择 R04 #6").check()
    page.get_by_label("案件标题").fill("SSH 集中认证失败复核")
    page.get_by_label("关联依据").fill("同一目标主机与来源地址，待核对账号授权")
    click("建立案件")
    expect(page.get_by_role("heading", name="案件工作台", exact=True)).to_be_visible()
    page.get_by_role("button", name="09:04:00", exact=False).click()
    expect(page.get_by_text("publickey / 50006", exact=True)).to_be_visible()
    expect(page.locator(".gateway")).to_have_count(0)
    page.locator(".el-message").last.wait_for(state="hidden", timeout=8000)
    page.screenshot(path=output / "linux.png", full_page=True)
    page.get_by_label("调查内容").fill("成功认证账号不同，需核对授权与会话")
    click("保存记录")
    expect(page.get_by_label("调查内容")).to_have_value("")
    click("预览报告")
    with page.expect_download() as exported:
        click("导出 Markdown")
    path = output / "IR-linux.md"
    exported.value.save_as(path)
    report = path.read_text(encoding="utf8")
    assert "认证失败 5 次，成功 1 次" in report and "demo-backup" not in report
    assert "bastion-a" not in report and "publickey" in report


def exercise_windows(page, output):
    def click(name):
        page.get_by_role("button", name=name, exact=True).click()

    click("日志导入")
    click("③ Windows 样例")
    click("导入并校验")
    expect(page.get_by_role("button", name="Windows 10 条", exact=True)).to_be_visible()
    page.get_by_label("Windows 主机筛选").fill("node-a.lab")
    page.get_by_label("登录类型", exact=True).fill("10")
    page.get_by_label("Windows 事件 ID").select_option("4625")
    click("查询")
    expect(page.get_by_role("button", name="Windows 5 条", exact=True)).to_be_visible()
    click("④ SSH 对照")
    click("导入并校验")
    expect(
        page.get_by_role("button", name="Linux SSH 2 条", exact=True)
    ).to_be_visible()
    page.locator("tr").filter(has_text="gateway-demo · Windows").get_by_role(
        "button", name="分析"
    ).click()
    expect(page.locator(".el-message").last).to_contain_text("增量分析")
    click("日志导入")
    page.get_by_role("button", name="gateway-demo · Windows").click()
    click("全量重算")
    expect(page.locator(".el-message").last).to_contain_text("全量分析")
    page.get_by_label("选择 R05 #7").check()
    page.get_by_label("选择 R02 #8").check()
    page.get_by_label("案件标题").fill("远程登录与下载时间线核对")
    page.get_by_label("关联依据").fill("同一出口地址，待核对主机与会话")
    click("建立案件")
    expect(page.get_by_role("heading", name="案件工作台", exact=True)).to_be_visible()
    page.get_by_role("button", name="00:59:50").click()
    expect(page.get_by_text("4624 / 808", exact=True)).to_be_visible()
    expect(page.locator(".peers")).to_contain_text("显示 3 / 7 条")
    page.locator(".peers summary").filter(has_text="jump-01").click()
    expect(page.locator(".peers code").last).to_be_visible()
    page.locator(".el-message").last.wait_for(state="hidden", timeout=8000)
    page.screenshot(path=output / "windows.png", full_page=True)
    click("预览报告")
    with page.expect_download() as exported:
        click("导出 Markdown")
    path = output / "IR-windows.md"
    exported.value.save_as(path)
    report = path.read_text(encoding="utf8")
    assert all(
        label in report
        for label in ("跨源候选", "Windows 登录失败 5 次", "请求级匹配", "4624")
    )
    assert not any(
        raw in report for raw in ("node-a.lab", "backup", "jump-01", "192.0.2.10")
    )

    with page.expect_download() as exported:
        click("导出 HTML")
    assert exported.value.suggested_filename == "IR-004.html"
    path = output / "IR-windows.html"
    exported.value.save_as(path)
    page.context.set_offline(True)
    try:
        page.goto(path.resolve().as_uri())
        expect(page.locator("h1")).to_have_text("远程登录与下载时间线核对")
        expect(page.locator("table").first.locator("tbody tr")).to_have_count(12)
        expect(page.locator("section code")).to_have_count(4)
        expect(page.locator("script,iframe,link,img,form")).to_have_count(0)
        expect(page.locator("body")).to_contain_text("跨源候选")
        expect(page.locator("body")).to_contain_text("请求级匹配")
        page.screenshot(path=output / "html.png")
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        page.emulate_media(media="print")
        page.set_viewport_size({"width": 1024, "height": 768})
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
    finally:
        page.context.set_offline(False)


def exercise_pages(page, url, output):
    """Seed a large alert through the API and verify UI state across page changes."""
    headers = {"X-SecLog": "1"}
    api = url + "api/"
    records = [",".join(HEADER)]
    for i in range(505):
        records.append(
            f"T{i:03},2026-11-01 10:00:00,bench-user,DOWNLOAD,SUCCESS,V-{i % 5},192.0.2.10,,"
        )
    batch = page.request.post(
        api + "imports",
        headers=headers,
        multipart={
            "source": "pages",
            "timezone": "UTC",
            "file": {
                "name": "test.csv",
                "mimeType": "text/csv",
                "buffer": "\n".join(records).encode(),
            },
        },
    )
    assert batch.json()["added"] == 505
    assert (
        page.request.post(
            api + "analyses", headers=headers, data={"source": "pages"}
        ).json()["added"]
        == 1
    )
    aid = page.request.get(api + "alerts?source=pages").json()["items"][0]["id"]
    created = page.request.post(
        api + "cases",
        headers=headers,
        data={
            "author": "Test",
            "owner": "Test",
            "reason": "Paging",
            "title": "时间线分页",
            "alert_ids": [aid],
        },
    )
    assert created.ok
    cid = created.json()["id"]
    first_note = created.json()["entries"][-1]["id"] + 1
    for i in range(52):
        assert page.request.post(
            f"{api}cases/{cid}/entries",
            headers=headers,
            data={"author": "Test", "kind": "笔记", "content": f"分页记录-{i:02}"},
        ).ok
    page.emulate_media(media="screen")
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(url)
    page.get_by_role("button", name="案件工作台", exact=True).click()
    buttons = page.locator(".track button")
    expect(buttons).to_have_count(50)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    history = page.get_by_role("group", name="调查历史", exact=True)
    expect(history).to_contain_text("第 1 / 3 页")
    expect(page.get_by_text("分页记录-00", exact=True)).to_have_count(0)
    page.get_by_label("调查内容").fill("末页核对")
    history.get_by_text("更早").click()
    expect(history).to_contain_text("第 2 / 3 页")
    history.get_by_text("更早").click()
    expect(page.get_by_text("分页记录-00", exact=True)).to_be_visible()
    expect(history.get_by_text("更早")).to_be_disabled()
    history.get_by_text("较新").click()
    expect(history).to_contain_text("第 2 / 3 页")
    expect(page.get_by_label("调查内容")).to_have_value("末页核对")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    search = page.get_by_role("form", name="筛选调查历史")
    search.get_by_label("关键词").fill("分页记录-0")
    search.get_by_label("历史类型").select_option(label="笔记")
    search.get_by_role("button", name="筛选记录").click()
    expect(search.get_by_role("status")).to_contain_text("匹配 10 条")
    expect(page.locator(".history article")).to_have_count(10)
    search.get_by_label("关键词").fill("分页记录")
    search.get_by_label("记录编号", exact=True).fill(str(first_note))
    search.get_by_role("button", name="定位记录").click()
    expect(page.locator(".history article[data-match]")).to_contain_text("分页记录-00")
    expect(history).to_contain_text("第 3 / 3 页")
    expect(page.get_by_label("调查内容")).to_have_value("末页核对")
    search.locator("summary").click()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.set_viewport_size({"width": 1280, "height": 860})
    page.locator(".history").screenshot(path=output / "history.png")
    page.set_viewport_size({"width": 390, "height": 844})
    search.get_by_role("button", name="清空筛选").click()
    history.get_by_text("更早").click()
    expect(history).to_contain_text("第 2 / 3 页")
    pager = page.locator(".timeline-pages")
    pager.locator(".btn-next").click()
    expect(buttons.first).to_contain_text("#T050")
    pager.locator("input").fill("11")
    pager.locator("input").press("Enter")
    expect(buttons).to_have_count(5)
    expect(history).to_contain_text("第 2 / 3 页")
    buttons.last.click()
    page.get_by_role("button", name="保存记录", exact=True).click()
    expect(page.get_by_label("调查内容")).to_have_value("")
    expect(pager).to_contain_text("第 11 / 11 页")
    expect(history).to_contain_text("第 1 / 3 页")
    pager.locator(".btn-prev").click()
    expect(buttons.first).to_contain_text("#T450")
    expect(page.locator("small").filter(has_text="· #T504")).to_be_visible()
    search.get_by_label("原事件编号", exact=True).fill("T504")
    search.get_by_role("button", name="筛选记录").click()
    expect(page.locator(".history article")).to_have_count(1)
    page.get_by_role("button", name="查看引用事件").click()
    expect(pager).to_contain_text("第 11 / 11 页")
    expect(page.locator(".track button.selected")).to_contain_text("#T504")
    expect(page.get_by_text("原始事件 #T504", exact=True)).to_be_visible()
    page.get_by_role("button", name="预览报告").click()
    expect(page.locator("pre")).to_contain_text("仅预览前 50 条")
    for label, ext in (("Markdown", "md"), ("HTML", "html")):
        with page.expect_download() as downloaded:
            page.get_by_role("button", name="导出 " + label).click()
        path = output / ("IR-pages." + ext)
        downloaded.value.save_as(path)
        text = path.read_text(encoding="utf8")
        assert (
            text.count("DOWNLOAD") == 505 and "末页核对" in text and "事件 T504" in text
        )

    with page.expect_download() as downloaded:
        page.get_by_role("button", name="导出分页报告 ZIP").click()
    folder = output / "offline"
    with ZipFile(downloaded.value.path()) as z:
        assert z.namelist() == ["index.html", "events-1.html", "events-2.html"]
        z.extractall(folder)
    page.context.set_offline(True)
    offline = page.context.new_page()
    try:
        offline.goto((folder / "index.html").resolve().as_uri())
        offline.locator("summary").first.click()
        offline.screenshot(path=output / "paged-index.png")
        offline.get_by_role("link", name="事实与时间线").click()
        expect(offline.locator("tbody tr")).to_have_count(500)
        offline.get_by_role("link", name="下一页").first.click()
        expect(offline.locator("tbody tr")).to_have_count(5)
        expect(offline.locator("tbody tr").last).to_contain_text("T504")
        offline.get_by_role("link", name="返回目录").last.click()
        expect(offline.locator("body")).to_contain_text("末页核对")
    finally:
        offline.close()
        page.context.set_offline(False)


def exercise_operations(page, output):
    def click(name):
        page.get_by_role("button", name=name, exact=True).click()

    def capture(name):
        page.screenshot(path=output / (name + ".png"), full_page=True)

    page.set_viewport_size({"width": 1440, "height": 940})
    click("安全态势")
    expect(page.get_by_role("heading", name="最新告警")).to_be_visible()
    assert page.locator("nav").evaluate(
        "n => new Set([...n.children].map(b => b.offsetTop)).size === 1"
    )
    capture("overview")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.set_viewport_size({"width": 1440, "height": 940})
    page.get_by_label("来源实例").select_option("gateway-demo")
    expect(page.locator(".donut")).to_have_text("7")
    page.get_by_title("查看当前告警").click()
    expect(page.get_by_label("来源实例")).to_have_value("gateway-demo")
    click("分析任务")
    expect(page.locator("tbody").first).to_contain_text("全量分析")
    page.get_by_label("分析来源").select_option("gateway-demo")
    capture("jobs")
    click("规则管理")
    click("配置 R02")
    capture("rules")
    page.get_by_label("不同对象数").fill("4")
    click("保存版本")
    expect(page.locator(".rule-line").nth(1)).to_contain_text("至少 4")
    click("用户权限")
    page.get_by_label("账号", exact=True).fill("演练观察员")
    password = secrets.token_urlsafe()
    page.get_by_label("初始口令").fill(password)
    click("创建账号")
    expect(page.locator("tbody")).to_contain_text("演练观察员")
    page.locator(".el-message").last.wait_for(state="hidden", timeout=7500)
    expect(page.get_by_label("初始口令")).to_have_value("")
    capture("accounts")
    click("案件工作台")
    page.get_by_text("案件权限", exact=True).click()
    page.get_by_label("演练观察员 的案件权限").select_option("read")
    click("保存权限")
    expect(page.get_by_text("已更新 演练观察员 的案件权限")).to_be_visible()
    capture("members")
    click("操作审计")
    click("校验并同步")
    expect(page.locator("tbody")).to_contain_text("请求异机归档")
    last = (
        page.locator("tbody tr")
        .first.locator("td")
        .first.inner_text()
        .removeprefix("#")
    )
    expect(page.get_by_text(f"上次确认 {last} / {last} 条")).to_be_visible(
        timeout=20000
    )
    click("校验审计链")
    expect(page.get_by_text("校验通过", exact=False)).to_be_visible()
    expect(page.locator("tbody")).to_contain_text("更新规则")
    page.locator(".el-message").last.wait_for(state="hidden", timeout=7500)
    capture("audit")
    click("退出登录")
    page.get_by_label("账号", exact=True).fill("演练观察员")
    page.get_by_label("口令", exact=True).fill(password)
    click("登录")
    expect(page.locator("nav")).to_be_visible()
    expect(page.locator("nav")).not_to_contain_text("用户权限")
    click("案件工作台")
    expect(page.locator(".picker option")).to_have_count(1)
    expect(page.get_by_text("此案件仅可查阅和导出")).to_be_visible()
    expect(page.get_by_label("调查内容")).to_have_count(0)
    click("日志导入")
    expect(page.get_by_text("当前账号仅可查阅日志与证据。")).to_be_visible()
    expect(page.get_by_role("button", name="导入并校验")).to_have_count(0)
    click("修改口令")
    replacement = secrets.token_urlsafe()
    page.get_by_label("当前口令").fill(password)
    page.get_by_label("新口令", exact=True).fill(replacement)
    page.get_by_label("确认新口令").fill(replacement)
    click("保存并退出")
    expect(page.get_by_role("heading", name="登录工作台")).to_be_visible()


def run():
    output = ROOT / "var" / "verification"
    output.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory() as tmp,
        socket.socket() as sock,
        sync_playwright() as p,
    ):
        sock.bind(("127.0.0.1", 0))
        share = Path(tmp) / "archive-share"
        share.mkdir()
        (share / ".seclog-archive").touch()
        app = create_app(Path(tmp), archive_dir=share)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            record = bool(os.getenv("RECORD"))
            browser = p.chromium.launch(
                channel=os.getenv("CHANNEL"), slow_mo=380 if record else 0
            )
            size = {"width": 1440, "height": 940}
            context = browser.new_context(
                viewport=size,
                record_video_dir=tmp if record else None,
                record_video_size=size if record else None,
            )
            page = context.new_page()
            page.set_default_timeout(5500)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on(
                "console",
                lambda m: errors.append(m.text) if m.type == "error" else None,
            )
            page.goto(f"http://127.0.0.1:{sock.getsockname()[1]}/")
            try:
                url = page.url
                page.get_by_label("初始化码").fill(app.state.setup)
                page.get_by_label("账号", exact=True).fill("值班分析员")
                page.get_by_label("口令", exact=True).fill(secrets.token_urlsafe())
                page.get_by_role("button", name="创建管理员并登录").click()
                page.get_by_role("button", name="日志导入", exact=True).click()
                exercise(page, output)
                exercise_pages(page, url, output)
                exercise_operations(page, output)
                assert not errors, errors
            except Exception:
                print(errors, page.locator("body").inner_text()[:550])
                page.screenshot(path=output / "failed.png")
                raise
            finally:
                context.close()
                if record:
                    page.video.save_as(output / "demo.webm")
                browser.close()
            print("Browser workflow OK", output)
        finally:
            server.should_exit = True
            thread.join(timeout=5)


if __name__ == "__main__":
    run()
