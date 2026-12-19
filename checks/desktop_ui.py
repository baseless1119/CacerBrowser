"""Offline smoke and layout tests for the built Vite client, using a synthetic IPC bridge.

    python checks/desktop_ui.py manager/dist --out path/to/screenshots

No manager, browser profile, native file picker, or network service is required.
"""
import argparse
import json
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


SIZES = [(980, 620), (1001, 620), (1100, 700), (1101, 700), (1240, 780),
         (1440, 900), (1920, 1080), (821, 620), (820, 620), (760, 620)]
MOCK = Path(__file__).with_name("desktop_mock.js")
LAYOUT = """panel => {
  const scroll = document.documentElement;
  const box = panel.getBoundingClientRect();
  const buttons = [...panel.querySelectorAll('button')].filter(el=>el.clientWidth>0);
  const side = document.querySelector('.sidebar');
  return {
    page: scroll.scrollWidth - scroll.clientWidth,
    width: panel.clientWidth,
    overflow: panel.scrollWidth - panel.clientWidth,
    sidebar: side.scrollWidth - side.clientWidth,
    clipped: buttons.filter(el=>el.getBoundingClientRect().right > box.right+1 ||
          el.getBoundingClientRect().left < box.left-1).length,
    visible: [...panel.querySelectorAll('tbody tr')].filter(el =>
          el.getBoundingClientRect().bottom <= innerHeight && el.getBoundingClientRect().top >= 0).length
  }
}"""


class Desktop:
    def __init__(self, browser, dist, out, scale=1):
        self.browser = browser
        self.dist = dist
        self.out = out
        self.metrics = {}
        self.errors = []
        self.ctx = browser.new_context(viewport={"width": 1240, "height": 780},
                                       locale="zh-CN", service_workers="block", device_scale_factor=scale)
        self.ctx.route("**/*", self.serve)
        self.page = self.ctx.new_page()
        self.page.set_default_timeout(5000)
        self.page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        self.page.add_init_script(path=str(MOCK))
        self.loc = self.page.locator
        self.js = self.page.evaluate

    def serve(self, route):
        url = urlsplit(route.request.url)
        if url.hostname != "cacer.test" or url.scheme != "https":
            self.errors.append("External request " + str(url.hostname))
            return route.abort()
        path = (self.dist / (url.path.strip("/") or "index.html")).resolve()
        if path.is_relative_to(self.dist) and path.is_file():
            return route.fulfill(path=str(path))
        return route.fulfill(status=404, body="")

    def start(self, case="normal"):
        if self.page.url != "about:blank":
            self.clean()
        self.page.set_viewport_size({"width": 1240, "height": 780})
        self.page.goto("https://cacer.test/?case=" + case)
        self.loc(".create-env").wait_for()
        if case not in {"cold", "late-cache", "list-error", "setup", "empty"}:
            self.loc(".env-state.online").first.wait_for()

    def clean(self):
        assert not self.errors, self.errors
        if self.page.url == "about:blank":
            return
        unknown = self.js("window.unhandled")
        assert unknown == [], unknown

    def shot(self, name):
        if self.out:
            self.page.mouse.move(0, 0)
            self.page.screenshot(path=str(self.out / (name + ".png")), animations="disabled")

    def navigate(self, label):
        self.loc(".nav").get_by_role("button", name=label, exact=True).click()
        expect(self.loc(".breadcrumb strong")).to_have_text(label)

    def button(self, label):
        return self.page.get_by_role("button", name=label, exact=True)

    def confirm(self, label):
        self.loc(".top-dialog-overlay").get_by_role("button", name=label, exact=True).click()

    def calls(self, name):
        return self.page.evaluate("(name) => calls.filter(c=>c.cmd===name).map(c=>c.a)", name)

    def layout(self, panel):
        result = self.loc(panel).evaluate(LAYOUT)
        assert all(result[key] == 0 for key in ("page", "overflow", "sidebar", "clipped")), result
        return result

    def history(self):
        self.start("history")
        expect(self.loc(".env-issue")).to_have_text("扩展同步失败")
        self.page.set_viewport_size({"width": 980, "height": 620})
        self.layout(".env-panel")
        self.navigate("启动记录")
        expect(self.loc(".history-table .status.online")).to_have_text("窗口已就绪")
        expect(self.loc(".history-table .status.failed")).to_have_count(2)
        expect(self.loc(".history-table .starting")).to_have_text("已请求启动")
        self.layout(".history-panel")
        self.js("window.failHistory=true")
        self.button("刷新").click()
        expect(self.loc(".history-panel [role=alert]")).to_contain_text("读取失败")
        assert "SECRET_MARKER" not in self.loc("body").inner_html()
        assert "KEY_MARKER" not in self.loc("body").inner_html()
        self.js("window.failHistory=false")
        self.button("刷新").click()
        expect(self.loc(".history-panel [role=alert]")).to_have_count(0)

    def downloads(self):
        self.start()
        self.navigate("下载记录")
        expect(self.loc(".dl-file")).to_have_count(5)
        for w, h in SIZES:
            self.page.set_viewport_size({"width": w, "height": h})
            self.metrics[f"downloads-{w}"] = self.layout(".downloads-panel")
            if w in {980, 1240, 821}:
                self.shot(f"downloads-{w}")
            detail = self.loc(".dl-file").nth(1)
            width_before = detail.bounding_box()["width"]
            detail.click()
            expect(self.loc(".dl-detail dd").nth(1)).to_have_text(self.js("downloadRows[1].path"))
            self.layout(".downloads-panel")
            assert abs(detail.bounding_box()["width"] - width_before) < 1, w
            assert self.loc(".dl-table").evaluate("""table =>
                [...table.querySelectorAll('.dl-actions, .dl-detail td')].every(cell =>
                    Math.abs(cell.getBoundingClientRect().right - table.getBoundingClientRect().right) < 1)
            """), w
            if w in {980, 760}:
                self.shot(f"downloads-{w}-detail")
            detail.click()
        self.page.set_viewport_size({"width": 980, "height": 620})
        self.button("切换深色主题").click()
        self.layout(".downloads-panel")
        self.shot("downloads-980-dark")
        self.button("切换浅色主题").click()
        self.loc(".dl-actions .secondary").first.click()
        assert self.calls("open_path") == [{"path": self.js("downloadRows[0].path")}]
        self.loc(".dl-actions .icon-button").nth(2).click()
        assert self.calls("reveal_path")[-1]["path"] == self.js("downloadRows[2].directory")
        self.page.get_by_label("按下载状态筛选").select_option("missing")
        expect(self.loc(".dl-file")).to_have_count(1)
        expect(self.loc(".dl-actions .secondary")).to_have_count(0)
        search = self.page.get_by_label("搜索下载记录")
        search.fill("no-match")
        self.button("重置筛选").click()
        search.fill("订单与结算")
        expect(self.loc(".dl-file")).to_have_count(1)
        self.button("清空全部记录").click()
        expect(self.loc(".dialog-text")).to_contain_text("筛选以外")
        expect(self.loc(".dialog-footer .secondary")).to_be_focused()
        self.confirm("取消")
        assert not self.calls("clear_downloads")
        self.js("window.failDownloads = true")
        self.button("刷新").click()
        self.loc(".dl-error").wait_for()
        expect(self.button("清空全部记录")).to_be_disabled()
        self.js("window.failDownloads = false")
        self.button("刷新").click()
        expect(self.loc(".dl-error")).to_have_count(0)
        self.button("清空全部记录").click()
        self.js("downloadRows.push({...downloadRows[0],id:'concurrent',filename:'later.txt'})")
        self.confirm("清空全部记录")
        expect(self.loc(".dl-file")).to_have_count(1)
        expect(self.loc(".dl-name")).to_have_text("later.txt")
        assert self.calls("clear_downloads") == [{"ids": ["dl0", "dl1", "dl2", "dl3", "dl4"]}]
        self.start()
        self.navigate("下载记录")
        self.loc(".dl-file").first.click()
        self.button("复制保存位置").click()
        assert self.js("window.copiedText === downloadRows[0].path")
        self.js("window.copyDenied = true")
        self.button("复制保存位置").click()
        self.page.get_by_text("复制失败，请选中保存位置手动复制").wait_for()
        refresh = self.button("刷新")
        expect(refresh).to_be_enabled()
        assert refresh.evaluate("""el => {
            const box = el.getBoundingClientRect();
            return el.contains(document.elementFromPoint(box.left+box.width/2,box.top+box.height/2));
        }"""), "A toast covered Refresh"
        refresh.evaluate("el => {window.delayDownloads=true;el.click()}")
        self.page.wait_for_function("typeof window.releaseDownloadRead === 'function'")
        self.button("移除此条记录").click()
        expect(self.loc(".dialog-text")).to_contain_text("订单核对表")
        self.confirm("移除记录")
        expect(self.loc(".dl-file")).to_have_count(4)
        self.js("releaseDownloadRead()")
        expect(self.loc(".dl-file").first).to_be_focused()
        expect(self.loc(".dl-file")).to_have_count(4)
        assert self.calls("clear_downloads") == [{"ids": ["dl0"]}]
        search.fill("日本")
        self.page.get_by_label("按下载状态筛选").select_option("missing")
        self.navigate("浏览器环境")
        self.navigate("下载记录")
        expect(search).to_have_value("日本")
        expect(self.page.get_by_label("按下载状态筛选")).to_have_value("missing")
        expect(self.loc(".dl-file")).to_have_count(1)

    def download_files(self):
        """Use the backend's actual Playwright event callbacks in an offline Edge context."""
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        try:
            from core import cli
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory(prefix="cacer-files-") as temp:
            root = Path(temp)
            folder, profiles = root / "downloads", root / "data/profiles"
            context = self.browser.new_context(accept_downloads=True, service_workers="block")
            context.route("**/*", lambda route: route.abort())
            try:
                first = context.new_page()
                cli._attach_download_persistence(context, folder, profiles_dir=profiles,
                                                 identity_id="demo", identity_name="下载核对")
                for index, page in enumerate((first, context.new_page())):
                    page.set_default_timeout(5000)
                    page.set_content('<a download="同名文件.txt">下载</a>')
                    page.evaluate("""data => document.querySelector('a').href =
                        URL.createObjectURL(new Blob([data], {type:'text/plain'}))""", f"data-{index}")
                    with page.expect_download():
                        page.locator("a").click()
                    page.wait_for_function("""() => document.getElementById('__cacer_download_toast_host__')
                        ?._cacerStack?.textContent.includes('下载完成')""")
                rows = cli._load_download_records(profiles)
                assert len(rows) == 2 and rows[0]["id"] != rows[1]["id"]
                assert [row["filename"] for row in rows] == ["同名文件 (1).txt", "同名文件.txt"]
                assert [Path(row["path"]).read_bytes() for row in rows] == [b"data-1", b"data-0"]
                assert all(row["status"] == "completed" and row["size"] == 6 for row in rows)
                assert sorted(folder.iterdir()) == sorted(Path(row["path"]) for row in rows)
                self.start()
                self.js("rows => downloadRows.splice(0, downloadRows.length, ...rows)",
                        [dict(row, exists=True) for row in rows])
                self.navigate("下载记录")
                expect(self.loc(".dl-file")).to_have_count(2)
                expect(self.loc(".dl-file").first).to_contain_text("同名文件 (1)")
                expect(self.loc(".downloads-panel .status.online")).to_have_count(2)
            finally:
                context.close()

    def full_download_log(self):
        self.start()
        self.js("""() => {
            for (let i = 5; i < 200; i++) downloadRows.push({...downloadRows[i % 5], id:'dl' + i});
        }""")
        self.navigate("下载记录")
        expect(self.loc(".dl-file")).to_have_count(200)
        # Headless Chromium uses overlay scrollbars. Reserve 17px to also test a
        # classic WebView2 gutter, including the old 760px body minimum.
        self.page.add_style_tag(content="html { width: calc(100% - 17px); }")
        for w, h in [(980, 620), (760, 620), (490, 310)]:
            self.page.set_viewport_size({"width": w, "height": h})
            assert self.js("document.body.scrollWidth <= document.documentElement.getBoundingClientRect().width")
            self.metrics[f"downloads-{w}-200"] = self.layout(".downloads-panel")
            self.loc(".dl-file").nth(1).click()
            self.layout(".downloads-panel")
            self.loc(".dl-file").nth(1).click()
            self.loc(".dl-file").last.scroll_into_view_if_needed()
            expect(self.loc(".dl-file").last).to_be_in_viewport()
            if h >= 480:
                tools = self.loc(".downloads-panel .toolbar")
                header = self.loc(".dl-table thead")
                assert abs(tools.bounding_box()["y"] - self.loc(".topbar").bounding_box()["height"]) < 1
                assert abs(header.bounding_box()["y"] - tools.bounding_box()["y"] - tools.bounding_box()["height"]) < 1
                self.page.get_by_label("搜索下载记录").click()
                self.page.keyboard.type("notes")
                expect(self.loc(".dl-file")).to_have_count(40)
                assert self.js("window.scrollY") == 0
                self.button("清空搜索").click()
                expect(self.page.get_by_label("搜索下载记录")).to_be_focused()
                expect(self.loc(".dl-file")).to_have_count(200)

    def scaled_downloads(self):
        for scale in (1.25, 1.5, 2):
            ui = Desktop(self.browser, self.dist, self.out, scale=scale)
            try:
                ui.start()
                ui.navigate("下载记录")
                if scale == 2:
                    ui.page.set_viewport_size({"width": 490, "height": 310})
                    ui.shot("downloads-490-dpr2")
                ui.js("""Object.assign(downloadRows[0], {
                    filename:'NO_SPACES'.repeat(100)+'.longsuffix',size:9007199254740991,
                    directory:'D:/'+('LONGPATH'.repeat(100)),identity_name:'超长环境'.repeat(120)})""")
                ui.button("刷新").click()
                expect(ui.loc(".dl-name").first).to_contain_text(".longsuffix")
                for width, height in [(980, 620), (round(980 / scale), round(620 / scale))]:
                    ui.page.set_viewport_size({"width": width, "height": height})
                    key = f"downloads-{width}-dpr{scale}"
                    self.metrics[key] = ui.layout(".downloads-panel")
                    assert ui.js("window.devicePixelRatio") == scale
                    assert ui.loc(".dl-table thead").bounding_box()["height"] < 45
                    assert self.metrics[key]["visible"] >= 2, self.metrics[key]
                    assert ui.loc(".dl-table").evaluate("""table =>
                        [...table.querySelectorAll('.dl-name, .dl-meta, .dl-status .status, .dl-actions button')]
                        .every(el => {
                            const rect=el.getBoundingClientRect(), cell=el.closest('td').getBoundingClientRect();
                            return rect.left >= cell.left-1 && rect.right <= cell.right+1 &&
                                el.scrollWidth <= el.clientWidth+1;
                        })"""), key
                    ui.loc(".dl-file").first.click()
                    ui.layout(".downloads-panel")
                    expect(ui.loc(".dl-detail dd").first).to_have_text(ui.js("downloadRows[0].filename"))
                    ui.loc(".dl-file").first.click()
                ui.clean()
            except Exception:
                ui.shot(f"failed-scale-{scale}")
                raise
            finally:
                ui.ctx.close()

    def environments(self):
        self.start()
        expect(self.loc(".nav-item")).to_have_count(10)
        assert self.js("[...document.querySelectorAll('.nav-item')].every(n=>n.tabIndex===0)")
        for w, h in SIZES:
            self.page.set_viewport_size({"width": w, "height": h})
            result = self.layout(".env-panel")
            self.metrics[f"environments-{w}"] = result
            if w in {980, 1240}:
                assert result["visible"] >= (6 if w == 980 else 8), result
                self.shot(f"environments-{w}")
            more = self.loc(".row-menu-btn").nth(result["visible"] - 1)
            more.press("Enter")
            menu = self.loc(".row-menu")
            expect(menu.get_by_role("menuitem").first).to_be_focused()
            box = menu.bounding_box()
            assert box["y"] >= 0 and box["y"] + box["height"] <= h, box
            if w == 1240:
                self.shot("environment-menu")
            self.page.keyboard.press("End")
            expect(menu.get_by_role("menuitem").last).to_be_focused()
            self.page.keyboard.press("ArrowDown")
            expect(menu.get_by_role("menuitem").first).to_be_focused()
            self.page.keyboard.press("Escape")
            expect(more).to_be_focused()
        self.page.set_viewport_size({"width": 980, "height": 620})
        self.page.keyboard.press("Control+k")
        search = self.page.get_by_label("搜索环境")
        expect(search).to_be_focused()
        search.fill("GB")
        expect(self.loc(".env-table tbody tr")).to_have_count(2)
        self.navigate("下载记录")
        self.navigate("浏览器环境")
        expect(search).to_have_value("GB")
        self.navigate("总览")
        self.loc(".stat-card.green, .stat-card:has(.green)").click()
        expect(self.loc(".env-table tbody tr")).to_have_count(1)
        expect(self.loc(".env-state")).to_have_text("运行中")
        self.loc("thead .env-check input").check()
        self.button("停止所选 1 个").click()
        expect(self.loc(".dialog-text")).to_contain_text("法国站")
        expect(self.loc(".dialog-text")).not_to_contain_text("日语版")
        self.confirm("确认停止")
        expect(self.loc(".env-table tbody tr")).to_have_count(0)
        assert self.calls("stop_identity") == [{"id": "testenv0"}]
        assert self.js("entries[1].running")
        self.start("many")
        expect(self.loc(".env-table tbody tr")).to_have_count(50)
        self.metrics["1000-dom"] = self.loc(".env-table *").count()
        self.button("下一页").click()
        expect(self.loc(".profile-name-btn").first).to_contain_text("50")
        self.js("window.scrollTo(0, 680)")
        self.page.wait_for_function("window.scrollY === 680")
        self.navigate("下载记录")
        self.navigate("浏览器环境")
        self.page.wait_for_function("window.scrollY === 680")
        expect(self.loc(".profile-name-btn").first).to_contain_text("50")
        search.fill("环境 999")
        expect(self.loc(".env-table tbody tr")).to_have_count(1)
        self.start("single")
        expect(self.loc(".env-table tbody tr")).to_have_count(1)
        self.start("fifty")
        expect(self.loc(".env-table tbody tr")).to_have_count(50)
        expect(self.button("下一页")).to_have_count(0)
        self.start("duplicate")
        expect(self.loc(".profile-name-btn").nth(2)).to_contain_text("stenv2")
        self.start("manual")
        assert "SECRET_MARKER" not in self.page.content()

    def fonts(self):
        self.start("fonts")
        launch = self.loc('[data-identity="testenv2"] .env-row-action')
        launch.click()
        expect(self.loc(".dialog-text")).to_contain_text("英国站")
        expect(self.loc(".dialog-text")).to_contain_text("1 个字体包，约 4.0 MB")
        self.confirm("暂不启动")
        expect(launch).to_be_enabled()
        assert not self.calls("install_runtime") and not self.calls("launch_identity")
        self.js("window.incomplete = true")
        launch.click()
        self.confirm("下载并启动")
        expect(self.loc(".dialog-text")).to_contain_text("仍有字体未就绪")
        assert not self.calls("launch_identity")
        self.loc(".top-dialog-overlay .dialog-footer button").last.click()
        self.js("window.incomplete = false")
        launch.click()
        self.confirm("下载并启动")
        expect(launch).to_be_enabled()
        assert self.calls("install_runtime") == [{"kind": "fonts", "proxy": "", "fontIds": ["needed"]}] * 2
        assert self.calls("launch_identity") == [{"id": "testenv2"}]
        launch.click()
        expect(launch).to_be_enabled()
        assert len(self.calls("install_runtime")) == 2 and len(self.calls("launch_identity")) == 2

    def loading(self):
        self.start("damaged")
        bad = self.loc('[data-identity="testenv2"]')
        expect(bad.locator(".profile-name-btn")).to_be_disabled()
        expect(bad).to_contain_text("配置异常 · testenv2")
        expect(self.loc('[data-identity="testenv3"] .env-row-action')).to_be_enabled()
        expect(self.loc(".env-table tr[draggable=true]")).to_have_count(0)
        self.button("查看目录 testenv2").click()
        assert self.calls("open_profile_dir") == [{"id": "testenv2"}]
        assert not self.calls("launch_identity")
        self.start("cold")
        expect(self.loc(".env-state").first).to_have_text("正在核对")
        expect(self.loc(".env-row-action:enabled")).to_have_count(0)
        expect(self.loc(".row-menu-btn:enabled")).to_have_count(0)
        self.js("deliverEnv()")
        expect(self.loc(".env-state.online")).to_have_count(1)
        self.start("late-cache")
        self.page.get_by_text("开始创建第一个环境").wait_for()
        self.js("deliverCache()")
        self.js("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        expect(self.loc(".profile-name-btn")).to_have_count(0)
        self.start("list-error")
        expect(self.loc(".work-notice.warn")).to_contain_text("列表读取失败")
        expect(self.loc(".env-row-action:enabled")).to_have_count(0)
        self.js("window.recovered=true")
        self.button("重新读取").click()
        self.loc(".env-state.online").wait_for()
        self.start("setup")
        self.loc(".create-env").click()
        self.button("日本 macOS").click()
        expect(self.button("生成环境")).to_be_disabled()
        self.button("前往配置").click()
        self.button("继续填写").click()
        expect(self.loc(".grid input").first).to_have_value("日本 macOS")
        self.button("放弃").click()

    def drafts(self):
        self.start()
        self.loc(".create-env").click()
        self.button("美国 Windows").click()
        self.button("日本 macOS").click()
        name = self.loc(".grid input").first
        expect(name).to_have_value("日本 macOS")
        name.fill("保留自定义名称")
        self.button("英国 Windows").click()
        expect(name).to_have_value("保留自定义名称")
        self.page.keyboard.press("Control+k")
        expect(self.page.get_by_label("搜索环境")).not_to_be_focused()
        self.button("手动代理").click()
        address = self.page.get_by_placeholder(re.compile("^127.0.0.1:8080"))
        address.fill("127.0.0.1:10001")
        self.button("测试代理").click()
        self.page.wait_for_function("!!window.deliverTest")
        address.fill("127.0.0.1:10002")
        self.js("deliverTest()")
        self.js("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        expect(self.loc(".proxy-check-result.ok")).to_have_count(0)
        self.js("window.deliverTest=null")
        self.button("测试代理").click()
        self.page.wait_for_function("!!window.deliverTest")
        self.js("deliverTest()")
        expect(self.loc(".proxy-check-result.ok")).to_contain_text("GitHub")
        self.button("订阅节点").click()
        source = self.loc(".form-net-section select").first
        source.select_option("demo")
        self.loc(".node-filter-input").fill("没匹配结果")
        source.select_option("small")
        expect(self.loc(".node-filter-input")).to_have_count(0)
        expect(self.loc(".node-picker option")).to_have_count(2)
        self.loc(".node-picker select").select_option("巴黎-小组")
        self.button("前往配置内核").click()
        self.button("继续填写").click()
        expect(name).to_have_value("保留自定义名称")
        expect(source).to_have_value("small")
        expect(self.loc(".node-picker select")).to_have_value("巴黎-小组")
        assert "10002" not in self.js("JSON.stringify(localStorage)")
        self.button("放弃").click()
        self.navigate("浏览器环境")
        self.loc(".create-env").click()
        expect(name).to_have_value("")
        self.button("放弃").click()

    def subscriptions(self):
        self.start("delayed-nodes")
        self.navigate("代理管理")
        self.button("查看节点").first.click()
        self.page.wait_for_function("!!window.deliverNodes")
        self.button("更新").first.click()
        expect(self.loc(".sub-node-chip")).to_have_count(2)
        self.js("deliverNodes()")
        self.button("收起").click()
        self.button("查看节点").first.click()
        expect(self.loc(".sub-node-chip")).to_have_count(2)
        expect(self.loc(".sub-node-chip").first).to_contain_text("更新后")
        first = len(self.calls("proxy_sources"))
        self.button("扫描本机代理").click()
        self.button("导入所选（2）").click()
        expect(self.loc(".clash-error")).to_have_text("第二项演示错误")
        self.shot("import-partial")
        assert len(self.calls("proxy_sources")) > first
        self.button("关闭").last.click()
        self.navigate("任务")
        self.button("查看并重试失败项").click()
        self.js("window.fixed=true")
        self.button("重试失败项（1）").click()
        expect(self.loc(".clash-list")).to_have_count(0)
        assert [c["value"] for c in self.calls("proxy_import")] == ["mock-a", "mock-b", "mock-b"]
        self.start("conflict")
        self.navigate("代理管理")
        self.button("扫描本机代理").click()
        self.loc(".clash-list button").first.click()
        expect(self.loc(".dialog-copy")).to_contain_text("日语版")
        expect(self.loc(".dialog-footer .secondary")).to_be_focused()
        self.confirm("跳过")
        expect(self.loc(".clash-list .sub-row")).to_have_count(2)
        self.loc(".clash-list button").first.click()
        self.confirm("按所选方式保存")
        expect(self.loc(".clash-list .sub-row")).to_have_count(1)
        assert [c["conflict"] for c in self.calls("proxy_import")] == ["ask", "ask", "copy"]

    def unsaved(self):
        self.start()
        self.loc(".create-env").click()
        self.loc(".grid input").first.fill("关闭前保留")
        self.button("保留草稿").click()
        self.js("requestWindowClose();requestWindowClose()")
        expect(self.loc(".top-dialog-overlay")).to_have_count(1)
        expect(self.loc(".dialog-footer .secondary")).to_be_focused()
        self.confirm("返回工作台")
        self.button("继续填写").click()
        expect(self.loc(".grid input").first).to_have_value("关闭前保留")
        self.button("放弃").click()
        self.loc(".profile-name-btn").nth(2).click()
        self.loc(".grid input").first.fill("尚未保存的修改")
        self.page.keyboard.press("Escape")
        self.confirm("继续编辑")
        expect(self.loc(".grid input").first).to_have_value("尚未保存的修改")
        self.button("取消").click()
        self.confirm("放弃修改")
        assert not self.calls("plugin:window|destroy")
        self.js("requestWindowClose()")
        self.page.wait_for_function("calls.some(c=>c.cmd==='plugin:window|destroy')")
        assert self.calls("plugin:window|destroy") == [{"label": "main"}]

    def editing(self):
        self.start()
        target = self.loc(".profile-name-btn").nth(2)
        target.click()
        extension = self.loc(".ext-toggle input")
        extension.uncheck()
        self.button("保存修改").click()
        expect(self.loc(".modal")).to_have_count(0)
        assert self.calls("edit_identity")[-1]["req"]["disabled_extensions"] == ["sample"]
        target.click()
        expect(extension).not_to_be_checked()
        extension.check()
        self.loc(".grid select").first.select_option("windows")
        self.button("保存修改").click()
        expect(self.loc(".dialog-copy")).to_contain_text("全部浏览资料")
        self.confirm("重建并保存")
        expect(self.loc(".modal")).to_have_count(0)
        assert len(self.calls("edit_identity")) == 1
        assert self.calls("rebuild_identity")[0]["req"]["disabled_extensions"] == []
        self.button("查看快照").click()
        expect(self.loc(".filter-pill.active")).to_contain_text("重建快照")

    def recovery(self):
        self.start()
        self.loc(".row-menu-btn").nth(2).click()
        self.page.get_by_role("menuitem", name="移至回收站").click()
        expect(self.loc(".dialog-footer .secondary")).to_be_focused()
        self.confirm("移至回收站")
        expect(self.loc(".profile-name-btn")).to_have_count(11)
        expect(self.loc(".profile-name-btn").nth(2)).to_be_focused()
        assert self.calls("delete_identity") == [{"id": "testenv2", "purge": False}]
        self.button("前往恢复").click()
        self.button("恢复").wait_for()
        self.shot("recovery")
        self.loc(".work-line .danger-text").click()
        expect(self.loc(".dialog-footer .secondary")).to_be_focused()
        self.confirm("取消")
        assert not self.calls("recovery_purge")
        self.button("恢复").click()
        self.button("查看环境").click()
        expect(self.loc(".profile-name-btn")).to_have_count(1)
        expect(self.loc(".profile-name-btn")).to_have_text("英国站 · 帮助中心")
        self.start()
        self.loc(".row-menu-btn").nth(3).click()
        self.page.get_by_role("menuitem", name="移至回收站").click()
        self.confirm("移至回收站")
        expect(self.loc(".profile-name-btn")).to_have_count(11)
        self.button("撤销移除").click()
        expect(self.loc(".profile-name-btn")).to_have_count(12)
        expect(self.button("撤销移除")).to_have_count(0)
        assert self.calls("recovery_restore") == [{
            "kind": "trash", "key": "testenv3", "asCopy": False, "archive": None
        }]

    def maintenance(self):
        self.start("interrupted")
        expect(self.loc(".dialog-copy")).to_contain_text("模拟更新未完成")
        self.confirm("打开所在文件夹")
        assert self.calls("reveal_path") == [{"path": "mock-backup"}]
        self.confirm("知道了")
        self.navigate("设置")
        self.page.get_by_role("tab", name="运行环境").click()
        assert self.calls("inactive_caches") == []
        self.button("查看其他版本的缓存").click()
        expect(self.loc(".cache-summary")).to_contain_text("engine-previous")
        expect(self.loc(".cache-summary")).to_contain_text("20.0 KB")
        assert len(self.calls("inactive_caches")) == 1
        assert len(self.calls("update_startup")) == 1
        self.start("late-settings")
        self.navigate("设置")
        self.page.get_by_role("tab", name="运行环境").click()
        address = self.page.get_by_placeholder(re.compile("留空则自动使用内置镜像"))
        typed = "http://127.0.0.1:8000"
        address.fill(typed)
        self.js("window.finishSettings()")
        self.button("清除").wait_for()
        expect(address).to_have_value(typed)
        self.button("保存").click()
        expect(self.button("保存")).to_be_disabled()
        self.js("window.refuseSave=true")
        self.button("清除").click()
        expect(self.loc(".dialog-copy")).to_contain_text("暂时无法写入")
        self.confirm("知道了")
        expect(address).to_have_value(typed)
        self.js("window.refuseSave=false")
        self.button("清除").click()
        expect(address).to_have_value("")
        assert self.calls("save_download_settings") == [
            {"settings": {"proxy": value}} for value in (typed, "", "")
        ]

    def updating(self):
        self.start()
        self.js("window.blocked='testenv0'")
        self.loc(".sidebar-update-btn").click()
        self.button("下载更新包").click()
        install = self.button("确认安装并重启")
        expect(install).to_be_disabled()
        assert not self.calls("stop_identity") and not self.calls("install_update")
        self.button("停止这些环境").click()
        self.confirm("确认停止")
        self.confirm("知道了")
        expect(self.loc(".task-update")).to_contain_text("停止未完成")
        self.shot("update-paused")
        expect(install).to_be_disabled()
        assert not self.calls("install_update")
        self.button("稍后安装").click()
        self.button("查看任务").click()
        self.js("window.blocked=null")
        self.button("重试停止").click()
        self.confirm("确认停止")
        expect(install).to_be_enabled()
        assert [arg["id"] for arg in self.calls("stop_identity")] == ["testenv0", "testenv1", "testenv0"]
        assert not self.calls("install_update")
        self.navigate("下载记录")
        self.js("window.delayClear=true")
        self.loc(".dl-file").first.click()
        self.button("移除此条记录").click()
        self.confirm("移除记录")
        self.page.wait_for_function("typeof finishClear === 'function'")
        self.navigate("任务")
        expect(install).to_be_disabled()
        expect(self.loc(".task-update")).to_contain_text("等待其他任务完成")
        self.js("window.finishClear()")
        expect(install).to_be_enabled()
        self.js("window.failList=true")
        install.click()
        expect(self.loc(".task-update")).to_contain_text("等待核对状态")
        assert not self.calls("install_update")
        self.js("window.failList=false")
        self.button("重新核对").click()
        expect(install).to_be_enabled()
        self.js("Object.assign(entries[3], {status:'starting',running:true})")
        install.click()
        expect(self.loc(".task-update")).to_contain_text("又有环境正在启动或运行")
        assert not self.calls("install_update")
        self.button("重试停止").click()
        self.confirm("确认停止")
        expect(install).to_be_enabled()
        install.click()
        self.page.wait_for_function("calls.some(c=>c.cmd==='install_update')")
        expect(self.loc(".nav button").first).to_be_disabled()
        assert self.calls("download_update") == self.calls("install_update") == [{"expected": "abc"}]

    def backups(self):
        self.start()
        self.js("window.chosen='one.sfx'")
        self.button("导入身份").click()
        expect(self.loc(".dialog-text")).to_contain_text("同 ID")
        expect(self.loc(".dialog-text")).to_contain_text("2.0 KB")
        self.confirm("取消")
        assert not self.calls("import_pack")
        self.button("导入身份").click()
        self.confirm("作为副本导入")
        self.confirm("知道了")
        assert self.calls("import_pack") == [{"file": "one.sfx", "token": "demo-single"}]
        assert not self.calls("stop_identity")
        self.loc('[data-identity="imported01"]').wait_for()
        self.start()
        self.loc(".row-menu-btn").first.click()
        self.page.get_by_role("menuitem", name=re.compile("导出身份")).click()
        self.navigate("设置")
        self.button("导出全部数据 (.zip)").click()
        self.button("导入全部数据 (.zip)").click()
        assert len(self.calls("pick_dialog")) == 3
        assert not self.calls("stop_identity")
        self.js("window.chosen='demo.zip'; window.delayPreview=true")
        self.button("导入全部数据 (.zip)").click()
        self.page.wait_for_function("typeof finishPreview === 'function'")
        expect(self.button("正在检查备份…")).to_be_disabled()
        expect(self.button("导出全部数据 (.zip)")).to_be_disabled()
        assert not self.calls("stop_identity") and not self.calls("import_all_data")
        self.js("window.delayPreview=false; window.finishPreview()")
        expect(self.loc(".dialog-copy")).to_contain_text("替换 2 个")
        expect(self.loc(".dialog-copy")).to_contain_text("法国站")
        self.shot("restore-preview")
        self.confirm("取消")
        assert not self.calls("stop_identity") and not self.calls("import_all_data")
        self.button("导入全部数据 (.zip)").click()
        self.confirm("继续恢复")
        self.confirm("停止并继续")
        self.confirm("知道了")
        assert self.calls("import_all_data") == [{"archive": "demo.zip", "token": "demo-preview"}]
        assert len(self.calls("stop_identity")) == 2


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("dist", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--browser", default="msedge")
    parser.add_argument("--only", nargs="+")
    args = parser.parse_args()
    assert (args.dist / "index.html").is_file()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.browser, headless=True)
        ui = Desktop(browser, args.dist.resolve(), args.out)
        try:
            for name in args.only or ["downloads", "download_files", "full_download_log", "scaled_downloads", "environments", "loading", "fonts", "drafts", "subscriptions",
                                      "editing", "unsaved", "recovery", "updating", "backups", "history", "maintenance"]:
                getattr(ui, name)()
                ui.clean()
                print("PASS", name, flush=True)
            if args.out:
                (args.out / "metrics.json").write_text(
                    json.dumps(ui.metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
        except Exception:
            print("Unexpected errors", ui.errors, ui.js("window.unhandled"))
            ui.shot("failure")
            raise
        finally:
            browser.close()


if __name__ == "__main__":
    main()
