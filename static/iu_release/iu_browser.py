#!/usr/bin/env python3
import os
import sys
from PyQt5.QtCore import QUrl, Qt, QTimer
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QTabWidget, QWidget, QVBoxLayout,
    QHBoxLayout, QPushButton, QLineEdit, QShortcut
)
from PyQt5.QtWebEngineWidgets import (
    QWebEngineView, QWebEnginePage, QWebEngineProfile, QWebEngineSettings
)

CRM_ORIGIN = "https://cps-cws.intellisored.com/"
CRM_HOST = "cps-cws.intellisored.com"
SEARCH_ALLOWED_ROLES = {
    "FLOOR_MANAGER", "CRM1", "CRM2", "CRM3", "CRM_FINAL", "DIRECTORS", "ROOT"
}


class SovereignPage(QWebEnginePage):
    def __init__(self, profile, browser_win, is_crm=False):
        super().__init__(profile, browser_win)
        self.browser_win = browser_win
        self.is_crm = is_crm
        self.featurePermissionRequested.connect(self._on_permission)

    def _on_permission(self, origin, feature):
        if feature in (
            QWebEnginePage.MediaAudioCapture,
            QWebEnginePage.MediaAudioVideoCapture,
            QWebEnginePage.Notifications,
        ):
            self.setFeaturePermission(origin, feature, QWebEnginePage.PermissionGrantedByUser)
        else:
            self.setFeaturePermission(origin, feature, QWebEnginePage.PermissionDeniedByUser)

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
            self.view.setContextMenuPolicy(Qt.NoContextMenu)

        self.btn_back.clicked.connect(self.view.back)
        self.btn_fwd.clicked.connect(self.view.forward)
        self.btn_reload.clicked.connect(self.view.reload)

        if self.show_search_bar:
            self.view.urlChanged.connect(self._sync_url_bar)

        layout.addWidget(self.view, 1)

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
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint)
        self.setStyleSheet("background:#020612; color:#ffffff;")
        self.current_role = ""
        self.on_login_page = True

        self.profile = QWebEngineProfile("iu_sovereign_profile", self)
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.AllowPersistentCookies)
        self.profile.setHttpCacheType(QWebEngineProfile.DiskHttpCache)
        self.profile.setHttpCacheMaximumSize(32 * 1024 * 1024)
        settings = self.profile.settings()
        settings.setAttribute(QWebEngineSettings.JavascriptEnabled, True)
        settings.setAttribute(QWebEngineSettings.JavascriptCanOpenWindows, True)
        settings.setAttribute(QWebEngineSettings.LocalStorageEnabled, True)
        settings.setAttribute(QWebEngineSettings.PlaybackRequiresUserGesture, False)
        settings.setAttribute(QWebEngineSettings.FullScreenSupportEnabled, True)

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
        self.tabs.setCornerWidget(self.btn_new_search, Qt.TopRightCorner)
        self.setCentralWidget(self.tabs)

        self.crm_tab = SovereignTab(self.profile, self, is_crm=True, show_search_bar=False)
        self.tabs.addTab(self.crm_tab, "CorePoint Workspace")
        self.tabs.tabBar().setTabButton(0, self.tabs.tabBar().RightSide, None)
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

    def _on_crm_url_changed(self, qurl: QUrl):
        path = qurl.path().lower()
        self.on_login_page = ("/login" in path) or ("sanctuary_splash" in path)
        self._sync_chrome_visibility()

    def _sync_chrome_visibility(self):
        if self.on_login_page or not self.current_role:
            self.tabs.setCornerWidget(None, Qt.TopRightCorner)
            self.btn_new_search.hide()
            self.tabs.tabBar().hide()
            return
        if self.current_role in SEARCH_ALLOWED_ROLES:
            self.tabs.setCornerWidget(self.btn_new_search, Qt.TopRightCorner)
            self.btn_new_search.show()
            self.tabs.tabBar().show()
        else:
            self.tabs.setCornerWidget(None, Qt.TopRightCorner)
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
    sys.exit(app.exec_())
