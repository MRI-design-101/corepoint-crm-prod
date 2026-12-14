import time
import base64
import subprocess
#!/usr/bin/env python3
import fcntl, sys as _sys
_iu_lock_fd = open("/tmp/iu_browser.lock", "w")
try:
    fcntl.flock(_iu_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    _sys.exit(0)

import os
import sys
from PyQt6.QtCore import QUrl, Qt, QTimer
from PyQt6.QtGui import QShortcut, QKeySequence
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QTabWidget, QWidget, QVBoxLayout,
    QHBoxLayout, QPushButton, QLineEdit, QLabel
)
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings, QWebEngineDownloadRequest

CRM_ORIGIN = "https://cps-cws.intellisored.com/"
CRM_HOST = "cps-cws.intellisored.com"
SEARCH_ALLOWED_ROLES = {
    "FLOOR_MANAGER", "CRM1", "CRM2", "CRM3", "CRM_FINAL", "DIRECTORS", "ROOT"
}



VAULT_PATH = os.path.expanduser("~/.local/share/iu_browser/portal_vault.json")
_LAST_AUTOSUBMIT = {}


def _load_portal_vault() -> dict:
    try:
        if os.path.exists(VAULT_PATH):
            with open(VAULT_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def _save_portal_cred(host: str, user: str, pwd: str) -> None:
    if not host or not user or not pwd or CRM_HOST in host.lower():
        return
    os.makedirs(os.path.dirname(VAULT_PATH), exist_ok=True)
    vault = _load_portal_vault()
    vault[host.lower()] = {
        "u": base64.b64encode(user.encode("utf-8")).decode("ascii"),
        "p": base64.b64encode(pwd.encode("utf-8")).decode("ascii"),
        "ts": int(time.time()),
    }
    tmp = VAULT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(vault, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, VAULT_PATH)


def _get_portal_cred(host: str):
    entry = _load_portal_vault().get((host or "").lower())
    if not entry:
        return None, None
    try:
        u = base64.b64decode(entry["u"]).decode("utf-8")
        pw = base64.b64decode(entry["p"]).decode("utf-8")
        return u, pw
    except Exception:
        return None, None


class SovereignPage(QWebEnginePage):
    def __init__(self, profile, browser_win, is_crm=False):
        super().__init__(profile, browser_win)
        self.browser_win = browser_win
        self.is_crm = is_crm
        self.featurePermissionRequested.connect(self._on_permission)

    def _on_permission(self, origin, feature):
        if feature in (
            QWebEnginePage.Feature.MediaAudioCapture,
            QWebEnginePage.Feature.MediaAudioVideoCapture,
            QWebEnginePage.Feature.Notifications,
        ):
            self.setFeaturePermission(origin, feature, QWebEnginePage.PermissionPolicy.PermissionGrantedByUser)
        else:
            self.setFeaturePermission(origin, feature, QWebEnginePage.PermissionPolicy.PermissionDeniedByUser)

    def javaScriptConsoleMessage(self, level, message, lineNumber, sourceID):
        if isinstance(message, str) and message.startswith("__IU_CRED_SAVE__:"):
            try:
                payload = json.loads(message[len("__IU_CRED_SAVE__:"):])
                _save_portal_cred(
                    payload.get("host", ""),
                    payload.get("user", ""),
                    payload.get("pass", ""),
                )
            except Exception:
                pass
            return
        super().javaScriptConsoleMessage(level, message, lineNumber, sourceID)

    def createWindow(self, win_type):
        return self.browser_win.open_external_tab(show_search_bar=False)


class SovereignTab(QWidget):
    def __init__(self, profile, browser_win, is_crm=False, show_search_bar=False):
        super().__init__()
        self.browser_win = browser_win
        self.is_crm = is_crm
        self.show_search_bar = show_search_bar

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.toolbar = QWidget()
        self.toolbar.setStyleSheet(
            "background:#020612; border-bottom:1px solid #1e293b; padding:3px 6px;"
        )
        tb_layout = QHBoxLayout(self.toolbar)
        tb_layout.setContentsMargins(6, 4, 6, 4)
        tb_layout.setSpacing(6)

        btn_style = (
            "QPushButton { background:#0f172a; color:#e2e8f0; border:1px solid #334155; "
            "border-radius:4px; padding:4px 10px; font-weight:bold; font-size:12px; } "
            "QPushButton:hover { background:#1e293b; color:#38bdf8; }"
        )
        self.btn_back = QPushButton("◀")
        self.btn_fwd = QPushButton("▶")
        self.btn_reload = QPushButton("↻")
        for b in (self.btn_back, self.btn_fwd, self.btn_reload):
            b.setStyleSheet(btn_style)
            tb_layout.addWidget(b)

        self.url_bar = QLineEdit()
        self.url_bar.setPlaceholderText("Search Google or enter website address...")
        self.url_bar.setStyleSheet(
            "background:#01040c; color:#ffffff; border:1px solid #38bdf8; "
            "border-radius:4px; padding:5px 10px; font-size:12px;"
        )
        self.url_bar.returnPressed.connect(self._navigate_from_bar)
        if self.show_search_bar:
            tb_layout.addWidget(self.url_bar, 1)
        else:
            self.url_bar.hide()
            tb_layout.addStretch(1)

        if self.is_crm:
            self.toolbar.hide()
        layout.addWidget(self.toolbar)

        self.view = QWebEngineView()
        self.page = SovereignPage(profile, browser_win, is_crm=is_crm)
        self.view.setPage(self.page)
        if self.is_crm:
            self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)

        self.btn_back.clicked.connect(self.view.back)
        self.btn_fwd.clicked.connect(self.view.forward)
        self.btn_reload.clicked.connect(self.view.reload)

        if self.show_search_bar:
            self.view.urlChanged.connect(self._sync_url_bar)
        if not self.is_crm:
            self.view.loadFinished.connect(self._on_external_load_finished)

        layout.addWidget(self.view, 1)

    def _on_external_load_finished(self, ok: bool):
        if not ok:
            return
        host = (self.view.url().host() or "").lower()
        if not host or CRM_HOST in host:
            return

        saved_u, saved_p = _get_portal_cred(host)
        now = time.time()
        can_submit = False
        if saved_u and saved_p:
            last = _LAST_AUTOSUBMIT.get(host, 0.0)
            if (now - last) > 25.0:
                can_submit = True
                _LAST_AUTOSUBMIT[host] = now

        js = f"""
        (function() {{
          const HOST = {json.dumps(host)};
          const SAVED_U = {json.dumps(saved_u or "")};
          const SAVED_P = {json.dumps(saved_p or "")};
          const AUTO_SUBMIT = {json.dumps(can_submit)};

          function setNativeValue(el, val) {{
            if (!el) return;
            const proto = Object.getPrototypeOf(el);
            const desc = Object.getOwnPropertyDescriptor(proto, 'value')
              || Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
            if (desc && desc.set) desc.set.call(el, val);
            else el.value = val;
            el.dispatchEvent(new Event('input', {{ bubbles: true }}));
            el.dispatchEvent(new Event('change', {{ bubbles: true }}));
          }}

          function findLoginFields() {{
            const pwd = Array.from(document.querySelectorAll('input[type="password"]'))
              .find(el => el.offsetParent !== null && !el.disabled);
            if (!pwd) return {{ user: null, pwd: null, form: null }};
            const form = pwd.closest('form') || document;
            const candidates = Array.from(form.querySelectorAll(
              'input[type="email"], input[type="text"], input[type="tel"], input:not([type])'
            )).filter(el => el.offsetParent !== null && !el.disabled && el !== pwd);
            const user = candidates.find(el => /user|email|login|account|id/i.test((el.name || '') + ' ' + (el.id || '') + ' ' + (el.placeholder || '')))
              || candidates[0] || null;
            return {{ user, pwd, form: pwd.closest('form') }};
          }}

          function emitSave(userEl, pwdEl) {{
            const u = userEl ? (userEl.value || '').trim() : '';
            const p = pwdEl ? (pwdEl.value || '') : '';
            if (u && p) {{
              console.log('__IU_CRED_SAVE__:' + JSON.stringify({{ host: HOST, user: u, pass: p }}));
            }}
          }}

          function bindAndFill() {{
            const {{ user, pwd, form }} = findLoginFields();
            if (!pwd) return false;

            if (!pwd.dataset.iuBound) {{
              pwd.dataset.iuBound = '1';
              if (form) {{
                form.addEventListener('submit', () => emitSave(user, pwd), true);
              }}
              pwd.addEventListener('keydown', (e) => {{
                if (e.key === 'Enter') emitSave(user, pwd);
              }}, true);
              const btns = (form || document).querySelectorAll('button, input[type="submit"]');
              btns.forEach(b => b.addEventListener('click', () => emitSave(user, pwd), true));
            }}

            if (SAVED_U && SAVED_P && !pwd.dataset.iuFilled) {{
              pwd.dataset.iuFilled = '1';
              if (user && !user.value) setNativeValue(user, SAVED_U);
              if (!pwd.value) setNativeValue(pwd, SAVED_P);

              if (AUTO_SUBMIT) {{
                setTimeout(() => {{
                  const root = form || document;
                  const submitBtn = root.querySelector('button[type="submit"], input[type="submit"]')
                    || Array.from(root.querySelectorAll('button')).find(b => /log\s*in|sign\s*in|submit|next|continue/i.test(b.textContent || ''));
                  if (submitBtn && !submitBtn.disabled) {{
                    submitBtn.click();
                  }} else if (form) {{
                    if (form.requestSubmit) form.requestSubmit();
                    else form.submit();
                  }}
                }}, 700);
              }}
            }}
            return true;
          }}

          if (!bindAndFill()) {{
            let tries = 0;
            const iv = setInterval(() => {{
              tries++;
              if (bindAndFill() || tries >= 12) clearInterval(iv);
            }}, 500);
          }}
        }})();
        """
        self.page.runJavaScript(js)

    def _sync_url_bar(self, qurl: QUrl):
        s = qurl.toString()
        self.url_bar.setText("" if CRM_HOST in s else s)

    def _navigate_from_bar(self):
        raw = self.url_bar.text().strip()
        if not raw or CRM_HOST in raw.lower():
            return
        if " " in raw or "." not in raw:
            target = QUrl(f"https://www.google.com/search?q={QUrl.toPercentEncoding(raw).data().decode()}")
        else:
            if not raw.startswith(("http://", "https://")):
                raw = "https://" + raw
            target = QUrl(raw)
        self.view.setUrl(target)


class SovereignBrowser(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("CorePoint Workspace")
        # Always frameless maximized (fills 100% of screen below taskbar with no titlebar)
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setStyleSheet("background:#020612; color:#ffffff;")
        self.current_role = ""
        self.on_login_page = True

        self.profile = QWebEngineProfile("iu_sovereign_profile", self)
        self.profile.setHttpUserAgent("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
        storage_dir = os.path.expanduser("~/.local/share/iu_browser")
        cache_dir = os.path.expanduser("~/.cache/iu_browser")
        os.makedirs(storage_dir, exist_ok=True)
        os.makedirs(cache_dir, exist_ok=True)
        self.profile.setPersistentStoragePath(storage_dir)
        self.profile.setCachePath(cache_dir)
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
        self.profile.downloadRequested.connect(self._handle_download)
        self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.DiskHttpCache)
        self.profile.setHttpCacheMaximumSize(32 * 1024 * 1024)
        settings = self.profile.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.AllowRunningInsecureContent, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True)

        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(False)
        self.tabs.setDocumentMode(True)
        self.tabs.tabCloseRequested.connect(self._close_tab)
        self.tabs.setStyleSheet(
            "QTabWidget::pane { border:none; background:#020612; } "
            "QTabBar::tab { background:#0f172a; color:#94a3b8; padding:6px 14px; "
            "border-right:1px solid #1e293b; font-weight:bold; font-size:11px; } "
            "QTabBar::tab:selected { background:#020612; color:#00f0ff; border-top:2px solid #00f0ff; }"
        )

        self.btn_new_search = QPushButton("🔍 + Search Web")
        self.btn_new_search.setStyleSheet(
            "QPushButton { background:#052e16; color:#10b981; border:1px solid #10b981; "
            "border-radius:4px; padding:4px 10px; margin:2px 6px; font-weight:bold; font-size:11px; } "
            "QPushButton:hover { background:#10b981; color:#000000; }"
        )
        self.btn_new_search.clicked.connect(self.open_search_tab)
        self.btn_new_search.hide()
        self.tabs.setCornerWidget(self.btn_new_search, Qt.Corner.TopRightCorner)
        self.setCentralWidget(self.tabs)

        # Download progress & completion toast bar (hidden until a download starts)
        self._dl_bar = QWidget()
        self._dl_bar.setStyleSheet(
            "background:#020612; border-top:1px solid #0088ff; padding:4px 10px;"
        )
        dl_layout = QHBoxLayout(self._dl_bar)
        dl_layout.setContentsMargins(6, 2, 6, 2)
        dl_layout.setSpacing(10)

        self._dl_label = QLabel("")
        self._dl_label.setStyleSheet("color:#38bdf8; font-weight:bold; font-size:11.5px; border:none;")
        dl_layout.addWidget(self._dl_label, 1)

        self._dl_open_btn = QPushButton("📂 Open Downloads")
        self._dl_open_btn.setStyleSheet(
            "QPushButton { background:#052e16; color:#10b981; border:1px solid #10b981; "
            "border-radius:4px; padding:3px 10px; font-weight:bold; font-size:11px; } "
            "QPushButton:hover { background:#10b981; color:#000000; }"
        )
        self._dl_open_btn.clicked.connect(
            lambda: subprocess.Popen(["xdg-open", os.path.expanduser("~/Downloads")])
        )
        dl_layout.addWidget(self._dl_open_btn)

        self._dl_close_btn = QPushButton("✕")
        self._dl_close_btn.setStyleSheet(
            "QPushButton { background:transparent; color:#94a3b8; border:1px solid #334155; "
            "border-radius:4px; padding:2px 7px; font-weight:bold; font-size:11px; } "
            "QPushButton:hover { color:#ffffff; border-color:#ef4444; }"
        )
        self._dl_close_btn.clicked.connect(lambda: self.statusBar().hide())
        dl_layout.addWidget(self._dl_close_btn)

        sb = self.statusBar()
        sb.setSizeGripEnabled(False)
        sb.setStyleSheet("QStatusBar { background:#020612; border:none; } QStatusBar::item { border:none; }")
        sb.addPermanentWidget(self._dl_bar, 1)
        sb.hide()

        self._dl_hide_timer = QTimer(self)
        self._dl_hide_timer.setSingleShot(True)
        self._dl_hide_timer.timeout.connect(lambda: self.statusBar().hide())

        self.crm_tab = SovereignTab(self.profile, self, is_crm=True, show_search_bar=False)
        self.tabs.addTab(self.crm_tab, "CorePoint Workspace")
        self.tabs.tabBar().setTabButton(0, self.tabs.tabBar().ButtonPosition.RightSide, None)
        self.tabs.tabBar().hide()  # Hidden on landing/login screen

        self.crm_tab.view.urlChanged.connect(self._on_crm_url_changed)
        self.crm_tab.view.setUrl(QUrl(CRM_ORIGIN))

        for seq in ("F12", "Ctrl+Shift+I", "Ctrl+Shift+J", "Ctrl+U", "Ctrl+L", "Alt+D"):
            sc = QShortcut(QKeySequence(seq), self)
            sc.activated.connect(lambda: None)

        self.role_timer = QTimer(self)
        self.role_timer.timeout.connect(self._poll_crm_role)
        self.role_timer.start(2000)

        self.showMaximized()

    def _handle_download(self, download):
        dl_dir = os.path.expanduser("~/Downloads")
        os.makedirs(dl_dir, exist_ok=True)
        fname = download.downloadFileName() or "download.bin"
        download.setDownloadDirectory(dl_dir)
        download.setDownloadFileName(fname)

        self._dl_hide_timer.stop()
        self._dl_label.setStyleSheet("color:#38bdf8; font-weight:bold; font-size:11.5px; border:none;")
        self._dl_label.setText(f"⬇ Downloading {fname}...")
        self.statusBar().show()

        def on_progress():
            rec = download.receivedBytes()
            tot = download.totalBytes()
            if tot > 0:
                pct = int((rec / tot) * 100)
                self._dl_label.setText(f"⬇ Downloading {fname} ({pct}%)...")
            else:
                kb = rec // 1024
                self._dl_label.setText(f"⬇ Downloading {fname} ({kb} KB)...")

        def on_state(state):
            if state == QWebEngineDownloadRequest.DownloadState.DownloadCompleted:
                self._dl_label.setStyleSheet("color:#10b981; font-weight:bold; font-size:11.5px; border:none;")
                self._dl_label.setText(f"✓ Saved {fname} to ~/Downloads")
                self._dl_hide_timer.start(8000)
            elif state in (
                QWebEngineDownloadRequest.DownloadState.DownloadCancelled,
                QWebEngineDownloadRequest.DownloadState.DownloadInterrupted,
            ):
                self._dl_label.setStyleSheet("color:#f87171; font-weight:bold; font-size:11.5px; border:none;")
                self._dl_label.setText(f"✕ Download failed: {fname}")
                self._dl_hide_timer.start(8000)

        download.receivedBytesChanged.connect(on_progress)
        download.stateChanged.connect(on_state)
        download.accept()

    def _on_crm_url_changed(self, qurl: QUrl):
        path = qurl.path().lower()
        self.on_login_page = ("/login" in path) or ("sanctuary_splash" in path)
        self._sync_chrome_visibility()

    def _sync_chrome_visibility(self):
        if self.on_login_page or not self.current_role:
            self.tabs.setCornerWidget(None, Qt.Corner.TopRightCorner)
            self.btn_new_search.hide()
            self.tabs.tabBar().hide()
            return
        if self.current_role in SEARCH_ALLOWED_ROLES:
            self.tabs.setCornerWidget(self.btn_new_search, Qt.Corner.TopRightCorner)
            self.btn_new_search.show()
            self.tabs.tabBar().show()
        else:
            self.tabs.setCornerWidget(None, Qt.Corner.TopRightCorner)
            self.btn_new_search.hide()
            if self.tabs.count() > 1:
                self.tabs.tabBar().show()
            else:
                self.tabs.tabBar().hide()
            return
        # Show tab bar when logged in if multiple tabs exist OR user has search permission
        if self.tabs.count() > 1 or self.current_role in SEARCH_ALLOWED_ROLES:
            self.tabs.tabBar().show()
        else:
            self.tabs.tabBar().hide()
        if self.current_role in SEARCH_ALLOWED_ROLES:
            self.btn_new_search.show()
        else:
            self.btn_new_search.hide()

    def _poll_crm_role(self):
        if os.path.exists("/var/lib/iu-os/MAINTENANCE_LOCK"):
            cur = self.crm_tab.view.url().path().lower()
            if "/locked" not in cur:
                for i in range(self.tabs.count() - 1, 0, -1):
                    self._close_tab(i)
                self.tabs.tabBar().hide()
                self.btn_new_search.hide()
                self.crm_tab.view.setUrl(QUrl(CRM_ORIGIN.rstrip("/") + "/locked"))
            return
        elif "/locked" in self.crm_tab.view.url().path().lower():
            self.crm_tab.view.setUrl(QUrl(CRM_ORIGIN))
            return
        js = (
            "(function(){"
            "if (window.location.pathname.toLowerCase().indexOf('/login') !== -1) return '__LOGIN__';"
            "if (document.querySelector('input[type=password], input[name=password], input[name=passkey]')) return '__LOGIN__';"
            "var txt = (document.body ? document.body.innerText : '').toUpperCase();"
            "if (txt.indexOf('INITIALIZE EXECUTIVE SESSION') !== -1 || txt.indexOf('OPERATOR USERNAME') !== -1) return '__LOGIN__';"
            "var roles = ['ROOT','DIRECTORS','FLOOR_MANAGER','CRM_FINAL','CRM3','CRM2','CRM1'];"
            "for (var i=0; i<roles.length; i++){ if (txt.indexOf(roles[i]) !== -1) return roles[i]; }"
            "var b = document.querySelector('.badge, [data-user-role]');"
            "return b ? (b.getAttribute('data-user-role') || b.innerText || '').trim().toUpperCase() : '';"
            "})();"
        )
        self.crm_tab.page.runJavaScript(js, self._apply_role)

    def _apply_role(self, role):
        r = str(role or "").strip().upper()
        if r == "__LOGIN__":
            self.on_login_page = True
            self.current_role = ""
        else:
            self.on_login_page = False
            self.current_role = r
        if self.current_role not in SEARCH_ALLOWED_ROLES:
            for i in range(self.tabs.count() - 1, 0, -1):
                w = self.tabs.widget(i)
                if getattr(w, "show_search_bar", False):
                    self._close_tab(i)
        self._sync_chrome_visibility()

    def open_external_tab(self, show_search_bar=False):
        tab = SovereignTab(self.profile, self, is_crm=False, show_search_bar=show_search_bar)
        idx = self.tabs.addTab(tab, "External Portal")
        self.tabs.setCurrentIndex(idx)
        self.tabs.tabBar().show()
        tab.view.titleChanged.connect(lambda t, w=tab: self._update_tab_title(w, t))
        return tab.page

    def open_search_tab(self):
        if self.current_role not in SEARCH_ALLOWED_ROLES or self.on_login_page:
            return
        tab = SovereignTab(self.profile, self, is_crm=False, show_search_bar=True)
        idx = self.tabs.addTab(tab, "Web Search")
        self.tabs.setCurrentIndex(idx)
        self.tabs.tabBar().show()
        tab.view.titleChanged.connect(lambda t, w=tab: self._update_tab_title(w, t))
        tab.view.setUrl(QUrl("https://www.google.com"))
        tab.url_bar.setFocus()

    def _update_tab_title(self, tab_widget, title):
        idx = self.tabs.indexOf(tab_widget)
        if idx > 0:
            clean = (title or "Portal").replace(CRM_HOST, "CorePoint")[:24]
            self.tabs.setTabText(idx, clean)

    def _close_tab(self, idx):
        if idx == 0:
            return
        w = self.tabs.widget(idx)
        self.tabs.removeTab(idx)
        if w:
            w.deleteLater()
        self._sync_chrome_visibility()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = SovereignBrowser()
    sys.exit(app.exec())
