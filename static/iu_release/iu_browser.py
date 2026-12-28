#!/usr/bin/env python3
import fcntl, sys as _sys
_iu_lock_fd = open("/tmp/iu_browser.lock", "w")
try:
    fcntl.flock(_iu_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    _sys.exit(0)

import base64
import datetime
import json
import mimetypes
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from PyQt6.QtCore import QUrl, Qt, QTimer, QObject, QEvent, pyqtSignal
from PyQt6.QtGui import QGuiApplication, QShortcut, QKeySequence
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QTabWidget, QWidget, QVBoxLayout,
    QHBoxLayout, QPushButton, QLineEdit, QLabel, QFileDialog, QScrollArea, QFrame, QComboBox, QMessageBox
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
_NATIVE_GESTURE = getattr(QEvent.Type, "NativeGesture", None)


def _vault_key(crm_user: str, host: str) -> str:
    u = (crm_user or "unauthenticated").strip().lower()
    h = (host or "").strip().lower()
    return f"{u}::{h}"


def _load_portal_vault() -> dict:
    try:
        if os.path.exists(VAULT_PATH):
            with open(VAULT_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def _save_portal_cred(crm_user: str, host: str, user: str, pwd: str) -> None:
    if not crm_user or not host or not user or not pwd or CRM_HOST in host.lower():
        return
    os.makedirs(os.path.dirname(VAULT_PATH), exist_ok=True)
    vault = _load_portal_vault()
    vault[_vault_key(crm_user, host)] = {
        "crm_user": crm_user.strip().lower(),
        "host": host.strip().lower(),
        "u": base64.b64encode(user.encode("utf-8")).decode("ascii"),
        "p": base64.b64encode(pwd.encode("utf-8")).decode("ascii"),
        "ts": int(time.time()),
    }
    tmp = VAULT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(vault, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, VAULT_PATH)


def _get_portal_cred(crm_user: str, host: str):
    if not crm_user or not host:
        return None, None
    entry = _load_portal_vault().get(_vault_key(crm_user, host))
    if not entry:
        return None, None
    try:
        u = base64.b64decode(entry["u"]).decode("utf-8")
        pw = base64.b64decode(entry["p"]).decode("utf-8")
        return u, pw
    except Exception:
        return None, None


def _list_user_vault_hosts(crm_user: str) -> list[tuple[str, str]]:
    if not crm_user:
        return []
    prefix = f"{crm_user.strip().lower()}::"
    out = []
    for k, v in _load_portal_vault().items():
        if k.startswith(prefix):
            try:
                u = base64.b64decode(v["u"]).decode("utf-8")
            except Exception:
                u = "?"
            out.append((v.get("host", k[len(prefix):]), u))
    return sorted(out)


def _delete_user_vault_host(crm_user: str, host: str) -> None:
    vault = _load_portal_vault()
    vk = _vault_key(crm_user, host)
    if vk in vault:
        del vault[vk]
        tmp = VAULT_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(vault, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, VAULT_PATH)


def _post_multipart_with_cookies(url: str, fields: dict, file_path: str, cookie_header: str) -> dict:
    boundary = f"----IUBrowserBoundary{uuid.uuid4().hex}"
    body = bytearray()
    for k, v in fields.items():
        if v is None:
            continue
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
        body.extend(f"{v}\r\n".encode("utf-8"))

    fname = os.path.basename(file_path)
    mime = mimetypes.guess_type(fname)[0] or "application/octet-stream"
    with open(file_path, "rb") as fh:
        fbytes = fh.read()
    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(
        f'Content-Disposition: form-data; name="file"; filename="{fname}"\r\nContent-Type: {mime}\r\n\r\n'.encode("utf-8")
    )
    body.extend(fbytes)
    body.extend(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    req = urllib.request.Request(url, data=bytes(body), method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    req.add_header("X-IU-Workstation", socket.gethostname())
    if cookie_header:
        req.add_header("Cookie", cookie_header)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


class ZoomLockFilter(QObject):
    def __init__(self, browser_win):
        super().__init__(browser_win)
        self.browser_win = browser_win

    def eventFilter(self, obj, event):
        etype = event.type()
        if etype == QEvent.Type.Wheel and (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.browser_win._apply_zoom_to_all_tabs()
            return True
        if _NATIVE_GESTURE is not None and etype == _NATIVE_GESTURE:
            self.browser_win._apply_zoom_to_all_tabs()
            return True
        if etype == QEvent.Type.KeyPress and (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            if event.key() in (
                Qt.Key.Key_Plus,
                Qt.Key.Key_Equal,
                Qt.Key.Key_Minus,
                Qt.Key.Key_Underscore,
                Qt.Key.Key_0,
            ):
                self.browser_win._apply_zoom_to_all_tabs()
                return True
        return super().eventFilter(obj, event)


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
        if self.is_crm and isinstance(message, str) and message.startswith("__IU_OPEN_TAB__:"):
            try:
                payload = json.loads(message[len("__IU_OPEN_TAB__:"):])
                target_url = (payload.get("url") or "").strip()
                if target_url.startswith(("http://", "https://")):
                    QTimer.singleShot(
                        0,
                        lambda u=target_url: self.browser_win.open_external_tab(url=u, show_search_bar=False),
                    )
            except Exception:
                pass
            return
        if isinstance(message, str) and message.startswith("__IU_CRED_SAVE__:"):
            try:
                payload = json.loads(message[len("__IU_CRED_SAVE__:"):])
                crm_user = getattr(self.browser_win, "current_username", "") or ""
                _save_portal_cred(
                    crm_user,
                    payload.get("host", ""),
                    payload.get("user", ""),
                    payload.get("pass", ""),
                )
            except Exception:
                pass
            return
        super().javaScriptConsoleMessage(level, message, lineNumber, sourceID)

    def chooseFiles(self, mode, old_files, accepted_mime_types):
        armed = getattr(self.browser_win, "_armed_attach_file", None)
        if armed and os.path.exists(armed):
            self.browser_win._armed_attach_file = None
            self.browser_win._show_toast(f"📎 Attached {os.path.basename(armed)}", "#10b981", auto_hide_ms=5000)
            return [armed]
        dl_dir = os.path.expanduser("~/Downloads")
        os.makedirs(dl_dir, exist_ok=True)
        if mode == QWebEnginePage.FileSelectionMode.FileSelectOpenMultiple:
            files, _ = QFileDialog.getOpenFileNames(self.browser_win, "Select Files to Attach", dl_dir)
            return files
        file_path, _ = QFileDialog.getOpenFileName(self.browser_win, "Select File to Attach", dl_dir)
        return [file_path] if file_path else []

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
        if not self.is_crm:
            self.btn_save_pdf = QPushButton("💾 Save PDF")
            self.btn_save_pdf.setStyleSheet(
                "QPushButton { background:#052e16; color:#10b981; border:1px solid #10b981; "
                "border-radius:4px; padding:4px 9px; font-weight:bold; font-size:11px; } "
                "QPushButton:hover { background:#10b981; color:#000000; }"
            )
            self.btn_save_pdf.clicked.connect(lambda: self.browser_win._export_tab_to_pdf(self))
            tb_layout.addWidget(self.btn_save_pdf)
            self.btn_popout = QPushButton("↗ Screen")
            self.btn_popout.setStyleSheet(
                "QPushButton { background:#0f172a; color:#38bdf8; border:1px solid #0088ff; "
                "border-radius:4px; padding:3px 8px; font-weight:bold; font-size:10.5px; } "
                "QPushButton:hover { background:#0088ff; color:#000000; }"
            )
            self.btn_popout.clicked.connect(lambda: self.browser_win._toggle_tab_popout(self))
            tb_layout.addWidget(self.btn_popout)
            self.btn_chrome = QPushButton("🌐 Chrome")
            self.btn_chrome.setToolTip("Open this portal in Google Chrome 159 (auto-updated) on the target monitor")
            self.btn_chrome.setStyleSheet(
                "QPushButton { background:#1e1b4b; color:#c4b5fd; border:1px solid #8b5cf6; "
                "border-radius:4px; padding:3px 8px; font-weight:bold; font-size:10.5px; } "
                "QPushButton:hover { background:#8b5cf6; color:#000000; }"
            )
            self.btn_chrome.clicked.connect(lambda: self.browser_win._open_tab_in_chrome(self))
            self.btn_chrome.setVisible(
                os.path.isfile("/usr/bin/google-chrome-stable")
                and os.access("/usr/bin/google-chrome-stable", os.X_OK)
            )
            tb_layout.addWidget(self.btn_chrome)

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

        def _on_any_load(_ok):
            self.view.setZoomFactor(getattr(self.browser_win, "_auto_zoom", 1.0))
            bridge_js = "window.__IU_NATIVE_TAB_BRIDGE__ = true;" if self.is_crm else ""
            self.page.runJavaScript(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});" + bridge_js
            )

        self.view.loadFinished.connect(_on_any_load)
        if not self.is_crm:
            self.view.loadFinished.connect(self._on_external_load_finished)

        layout.addWidget(self.view, 1)

    def _on_external_load_finished(self, ok: bool):
        if not ok:
            return
        host = (self.view.url().host() or "").lower()
        if not host or CRM_HOST in host:
            return

        crm_user = getattr(self.browser_win, "current_username", "") or ""
        saved_u, saved_p = _get_portal_cred(crm_user, host)
        now = time.time()
        can_submit = False
        if crm_user and saved_u and saved_p:
            vault_id = _vault_key(crm_user, host)
            last = _LAST_AUTOSUBMIT.get(vault_id, 0.0)
            if (now - last) > 25.0:
                can_submit = True
                _LAST_AUTOSUBMIT[vault_id] = now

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
              if (form) form.addEventListener('submit', () => emitSave(user, pwd), true);
              pwd.addEventListener('keydown', (e) => {{ if (e.key === 'Enter') emitSave(user, pwd); }}, true);
              (form || document).querySelectorAll('button, input[type="submit"]').forEach(
                b => b.addEventListener('click', () => emitSave(user, pwd), true)
              );
            }}

            if (SAVED_U && SAVED_P && !pwd.dataset.iuFilled) {{
              pwd.dataset.iuFilled = '1';
              if (user && !user.value) setNativeValue(user, SAVED_U);
              if (!pwd.value) setNativeValue(pwd, SAVED_P);

              if (AUTO_SUBMIT) {{
                setTimeout(() => {{
                  const root = form || document;
                  root.querySelectorAll('input[type="checkbox"]').forEach(cb => {{
                    const meta = ((cb.id || '') + ' ' + (cb.name || '')).toLowerCase();
                    const req = cb.required || cb.getAttribute('data-val-range-min') === 'True' || /terms|accept|agree/i.test(meta);
                    if (req && !cb.checked && !cb.disabled) {{
                      cb.checked = true;
                      cb.dispatchEvent(new Event('input', {{ bubbles: true }}));
                      cb.dispatchEvent(new Event('change', {{ bubbles: true }}));
                    }}
                  }});

                  const submitBtn = root.querySelector('button[type="submit"], input[type="submit"]')
                    || Array.from(root.querySelectorAll('button')).find(b => /log\\s*in|sign\\s*in|submit|next|continue/i.test(b.textContent || ''));
                  if (submitBtn && !submitBtn.disabled) submitBtn.click();
                  else if (form) {{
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
            target = QUrl(f"https://duckduckgo.com/?q={QUrl.toPercentEncoding(raw).data().decode()}")
        else:
            if not raw.startswith(("http://", "https://")):
                raw = "https://" + raw
            target = QUrl(raw)
        self.view.setUrl(target)


from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


class PopoutTabWindow(QWidget):
    """Frameless companion window hosting a live reparented SovereignTab on an external monitor."""

    def __init__(self, browser_win, tab_widget, screen):
        super().__init__(None)
        self.browser_win = browser_win
        self.tab_widget = tab_widget
        self.target_screen = screen
        self._skip_close_hook = False

        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("PopoutTabWindow { background:#020612; border:1px solid #1e3a5f; }")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        hdr = QFrame()
        hdr.setFixedHeight(30)
        hdr.setStyleSheet("QFrame { background:#071022; border-bottom:1px solid #0ea5e9; }")
        hlay = QHBoxLayout(hdr)
        hlay.setContentsMargins(10, 2, 6, 2)
        hlay.setSpacing(6)

        self.lbl_screen = QLabel("")
        self.lbl_screen.setStyleSheet(
            "background:#0c4a6e; color:#e0f2fe; border:1px solid #38bdf8; "
            "border-radius:3px; padding:1px 6px; font-size:10px; font-weight:bold;"
        )
        hlay.addWidget(self.lbl_screen)

        self.lbl_title = QLabel("Portal")
        self.lbl_title.setStyleSheet(
            "color:#f1f5f9; font-size:11px; font-weight:bold; border:none; background:transparent;"
        )
        hlay.addWidget(self.lbl_title, 1)

        self.btn_next_scr = QPushButton("↗ Next")
        self.btn_next_scr.setStyleSheet(
            "QPushButton { background:#0f172a; color:#38bdf8; border:1px solid #0088ff; "
            "border-radius:3px; padding:2px 8px; font-size:10px; font-weight:bold; } "
            "QPushButton:hover { background:#0088ff; color:#000000; }"
        )
        self.btn_next_scr.clicked.connect(lambda: self.browser_win._cycle_tab_screen(self.tab_widget))
        hlay.addWidget(self.btn_next_scr)

        self.btn_dock = QPushButton("↙ Dock")
        self.btn_dock.setStyleSheet(
            "QPushButton { background:#052e16; color:#34d399; border:1px solid #10b981; "
            "border-radius:3px; padding:2px 8px; font-size:10px; font-weight:bold; } "
            "QPushButton:hover { background:#10b981; color:#000000; }"
        )
        self.btn_dock.clicked.connect(lambda: self.browser_win._dock_tab(self.tab_widget))
        hlay.addWidget(self.btn_dock)

        self.btn_close = QPushButton("✕")
        self.btn_close.setFixedWidth(26)
        self.btn_close.setStyleSheet(
            "QPushButton { background:#450a0a; color:#fca5a5; border:1px solid #ef4444; "
            "border-radius:3px; padding:2px 4px; font-size:10px; font-weight:bold; } "
            "QPushButton:hover { background:#ef4444; color:#000000; }"
        )
        self.btn_close.clicked.connect(lambda: self.browser_win._close_popout_tab(self.tab_widget))
        hlay.addWidget(self.btn_close)

        outer.addWidget(hdr)

        self.body_lay = QVBoxLayout()
        self.body_lay.setContentsMargins(0, 0, 0, 0)
        self.body_lay.setSpacing(0)
        outer.addLayout(self.body_lay, 1)

    def snap_to_screen(self, screen, disp_num, has_other_ext):
        self.target_screen = screen
        geo = screen.availableGeometry()
        out_name = screen.name() or f"Display-{disp_num}"
        self.lbl_screen.setText(f"MON {disp_num} · {out_name}")
        self.btn_next_scr.setVisible(has_other_ext)
        self.setGeometry(geo)
        if not self.isVisible():
            self.show()
        if self.windowHandle() is not None:
            self.windowHandle().setScreen(screen)
        self.setGeometry(geo)
        self.raise_()
        zoom = self.browser_win._compute_zoom_for_geometry(geo.width(), geo.height())
        if hasattr(self.tab_widget, "view"):
            self.tab_widget.view.setZoomFactor(zoom)
            self.tab_widget.view.update()
        QTimer.singleShot(80, lambda s=screen: self._reapply_geo(s))

    def _reapply_geo(self, screen):
        if self._skip_close_hook or not self.isVisible():
            return
        if screen not in QGuiApplication.screens():
            return
        geo = screen.availableGeometry()
        if self.windowHandle() is not None:
            self.windowHandle().setScreen(screen)
        self.setGeometry(geo)

    def closeEvent(self, event):
        if self._skip_close_hook:
            super().closeEvent(event)
            return
        event.ignore()
        self.browser_win._dock_tab(self.tab_widget)


class SovereignBrowser(QMainWindow):
    storjSyncCompleted = pyqtSignal(int, dict)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("CorePoint Workspace")
        # Always frameless maximized (fills 100% of screen below taskbar with no titlebar)
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setStyleSheet("background:#020612; color:#ffffff;")
        self.current_role = ""
        self.on_login_page = True

        self.profile = QWebEngineProfile("iu_sovereign_profile", self)
        self.profile.setHttpUserAgent("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36")
        storage_dir = os.path.expanduser("~/.local/share/iu_browser")
        cache_dir = os.path.expanduser("~/.cache/iu_browser")
        os.makedirs(storage_dir, exist_ok=True)
        os.makedirs(cache_dir, exist_ok=True)
        self.profile.setPersistentStoragePath(storage_dir)
        self.profile.setCachePath(cache_dir)
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
        self._active_downloads = []
        self.profile.downloadRequested.connect(self._handle_download)
        try:
            def_prof = QWebEngineProfile.defaultProfile()
            if def_prof and def_prof is not self.profile:
                def_prof.downloadRequested.connect(self._handle_download)
        except Exception:
            pass
        self._crm_cookies = {}
        self.profile.cookieStore().cookieAdded.connect(self._on_cookie_added)
        self.profile.cookieStore().cookieRemoved.connect(self._on_cookie_removed)
        self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.DiskHttpCache)
        self.profile.setHttpCacheMaximumSize(32 * 1024 * 1024)
        settings = self.profile.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled, True)
        plugins_attr = getattr(QWebEngineSettings.WebAttribute, "PluginsEnabled", None)
        if plugins_attr is not None:
            settings.setAttribute(plugins_attr, True)
            try:
                QWebEngineProfile.defaultProfile().settings().setAttribute(plugins_attr, True)
            except Exception:
                pass
        pdf_attr = getattr(QWebEngineSettings.WebAttribute, "PdfViewerEnabled", None)
        if pdf_attr is not None:
            settings.setAttribute(pdf_attr, True)
            try:
                QWebEngineProfile.defaultProfile().settings().setAttribute(pdf_attr, True)
            except Exception:
                pass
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
        self.current_username = ""
        self.current_full_name = ""
        self.active_client = None
        self._armed_attach_file = None
        self._downloads_history = []
        self.storjSyncCompleted.connect(self._on_storj_sync_completed)

        self._corner_box = QWidget()
        corner_lay = QHBoxLayout(self._corner_box)
        corner_lay.setContentsMargins(0, 0, 4, 0)
        corner_lay.setSpacing(5)

        self.lbl_ctx_badge = QLabel("👤 Guest • 🎯 No Client")
        self.lbl_ctx_badge.setStyleSheet(
            "background:#01040c; color:#38bdf8; border:1px solid rgba(56,189,248,0.45); "
            "border-radius:4px; padding:3px 8px; font-weight:bold; font-size:10.5px;"
        )
        corner_lay.addWidget(self.lbl_ctx_badge)

        self.btn_vault = QPushButton("🔑 Vault")
        self.btn_vault.setStyleSheet(
            "QPushButton { background:#0f172a; color:#fbbf24; border:1px solid #f59e0b; "
            "border-radius:4px; padding:3px 8px; font-weight:bold; font-size:10.5px; } "
            "QPushButton:hover { background:#f59e0b; color:#000000; }"
        )
        self.btn_vault.clicked.connect(self._open_user_vault_dialog)
        corner_lay.addWidget(self.btn_vault)

        self.btn_downloads_tray = QPushButton("📥 Downloads (0)")
        self.btn_downloads_tray.setStyleSheet(
            "QPushButton { background:#052e16; color:#10b981; border:1px solid #10b981; "
            "border-radius:4px; padding:3px 9px; font-weight:bold; font-size:10.5px; } "
            "QPushButton:hover { background:#10b981; color:#000000; }"
        )
        self.btn_downloads_tray.clicked.connect(self._toggle_downloads_tray)
        corner_lay.addWidget(self.btn_downloads_tray)

        self.btn_switch_screen = QPushButton("🖥 Screen")
        self.btn_switch_screen.setStyleSheet(
            "QPushButton { background:#0f172a; color:#38bdf8; border:1px solid #0088ff; "
            "border-radius:4px; padding:3px 8px; font-weight:bold; font-size:10.5px; } "
            "QPushButton:hover { background:#0088ff; color:#000000; }"
        )
        self.btn_switch_screen.clicked.connect(self._cycle_screen)
        corner_lay.addWidget(self.btn_switch_screen)
        corner_lay.addWidget(self.btn_new_search)

        self.tabs.setCornerWidget(self._corner_box, Qt.Corner.TopRightCorner)

        self._central_wrap = QWidget()
        central_lay = QVBoxLayout(self._central_wrap)
        central_lay.setContentsMargins(0, 0, 0, 0)
        central_lay.setSpacing(0)
        central_lay.addWidget(self.tabs, 1)

        self._dl_tray = QFrame()
        self._dl_tray.setStyleSheet("background:#020612; border-top:2px solid #0088ff;")
        self._dl_tray.setMaximumHeight(230)
        self._dl_tray.hide()
        tray_lay = QVBoxLayout(self._dl_tray)
        tray_lay.setContentsMargins(10, 6, 10, 6)
        tray_lay.setSpacing(6)

        tray_hdr = QHBoxLayout()
        lbl_tray_title = QLabel("📥 DOWNLOADS & CLIENT-LINKED STORJ VAULT (VIEW • ATTACH • LINK CLIENT)")
        lbl_tray_title.setStyleSheet("color:#38bdf8; font-weight:bold; font-size:11px; border:none;")
        tray_hdr.addWidget(lbl_tray_title, 1)

        btn_open_dir = QPushButton("📂 Open ~/Downloads")
        btn_open_dir.setStyleSheet(
            "QPushButton { background:#0f172a; color:#10b981; border:1px solid #10b981; border-radius:4px; padding:3px 9px; font-size:10.5px; font-weight:bold; }"
        )
        btn_open_dir.clicked.connect(lambda: subprocess.Popen(["xdg-open", os.path.expanduser("~/Downloads")]))
        tray_hdr.addWidget(btn_open_dir)

        btn_close_tray = QPushButton("✕ Hide")
        btn_close_tray.setStyleSheet(
            "QPushButton { background:transparent; color:#94a3b8; border:1px solid #334155; border-radius:4px; padding:3px 8px; font-size:10.5px; font-weight:bold; }"
        )
        btn_close_tray.clicked.connect(self._dl_tray.hide)
        tray_hdr.addWidget(btn_close_tray)
        tray_lay.addLayout(tray_hdr)

        self._dl_scroll = QScrollArea()
        self._dl_scroll.setWidgetResizable(True)
        self._dl_scroll.setStyleSheet("QScrollArea { border:none; background:#01040c; }")
        self._dl_list_box = QWidget()
        self._dl_list_box.setStyleSheet("background:#01040c;")
        self._dl_list_lay = QVBoxLayout(self._dl_list_box)
        self._dl_list_lay.setContentsMargins(6, 6, 6, 6)
        self._dl_list_lay.setSpacing(5)
        self._dl_list_lay.addStretch(1)
        self._dl_scroll.setWidget(self._dl_list_box)
        tray_lay.addWidget(self._dl_scroll, 1)

        central_lay.addWidget(self._dl_tray)
        self.setCentralWidget(self._central_wrap)

        self._dl_bar = QWidget()
        self._dl_bar.setStyleSheet("background:#020612; border-top:1px solid #0088ff; padding:4px 10px;")
        dl_layout = QHBoxLayout(self._dl_bar)
        dl_layout.setContentsMargins(6, 2, 6, 2)
        dl_layout.setSpacing(10)

        self._dl_label = QLabel("")
        self._dl_label.setStyleSheet("color:#38bdf8; font-weight:bold; font-size:11.5px; border:none;")
        dl_layout.addWidget(self._dl_label, 1)

        self._dl_tray_btn = QPushButton("📥 View / Attach")
        self._dl_tray_btn.setStyleSheet(
            "QPushButton { background:#052e16; color:#10b981; border:1px solid #10b981; border-radius:4px; padding:3px 10px; font-weight:bold; font-size:11px; }"
        )
        self._dl_tray_btn.clicked.connect(self._toggle_downloads_tray)
        dl_layout.addWidget(self._dl_tray_btn)

        self._dl_close_btn = QPushButton("✕")
        self._dl_close_btn.setStyleSheet(
            "QPushButton { background:transparent; color:#94a3b8; border:1px solid #334155; border-radius:4px; padding:2px 7px; font-weight:bold; font-size:11px; }"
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

        self._screen_idx = 0
        self._popouts = {}
        self._popout_titles = {}
        self._hooked_screens = set()
        self._auto_zoom = 1.0
        app = QGuiApplication.instance()
        if app:
            self._zoom_filter = ZoomLockFilter(self)
            app.installEventFilter(self._zoom_filter)
            app.screenAdded.connect(self._on_screens_changed)
            app.screenRemoved.connect(self._on_screens_changed)
            app.primaryScreenChanged.connect(self._on_screens_changed)
        QTimer.singleShot(150, self._fit_to_active_screen)

        self._ctx_timer = QTimer(self)
        self._ctx_timer.timeout.connect(self._sync_crm_context)
        self._ctx_timer.start(2500)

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

    def _compute_zoom_for_geometry(self, width: int, height: int) -> float:
        if width <= 1024:
            return 0.78
        if height <= 720 or width <= 1280:
            return 0.80
        if width <= 1366 or height <= 768:
            return 0.85
        if width <= 1440:
            return 0.92
        return 1.0

    def _apply_zoom_to_all_tabs(self):
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if hasattr(w, "view"):
                w.view.setZoomFactor(self._auto_zoom)

    def _ordered_screens(self):
        screens = list(QGuiApplication.screens())
        if not screens:
            return []
        primary = QGuiApplication.primaryScreen() or screens[0]
        others = [s for s in screens if s != primary]
        others.sort(key=lambda s: (s.geometry().x(), s.geometry().y(), s.name()))
        ordered = [primary] + others
        for s in ordered:
            sid = id(s)
            if sid not in self._hooked_screens:
                self._hooked_screens.add(sid)
                try:
                    s.availableGeometryChanged.connect(
                        lambda _g: QTimer.singleShot(200, self._sync_all_screens)
                    )
                except Exception:
                    pass
        return ordered

    def _pick_free_ext_screen(self, ext_screens):
        occupied = {w.target_screen for w in self._popouts.values()}
        for s in ext_screens:
            if s not in occupied:
                return s
        return ext_screens[0]

    def _refresh_popout_buttons(self):
        screens = self._ordered_screens()
        multi = len(screens) > 1
        ext_screens = screens[1:]
        for i in range(1, self.tabs.count()):
            w = self.tabs.widget(i)
            btn = getattr(w, "btn_popout", None)
            if btn is not None:
                btn.setVisible(multi)
                if multi:
                    target = self._pick_free_ext_screen(ext_screens)
                    t_num = screens.index(target) + 1
                    t_name = target.name() or f"Mon {t_num}"
                    btn.setText(f"↗ {t_name}")
                    btn.setToolTip(f"Pop this live tab out onto Monitor {t_num} ({t_name})")
        for w, win in list(self._popouts.items()):
            btn = getattr(w, "btn_popout", None)
            if btn is None:
                continue
            if not multi:
                btn.setVisible(False)
                continue
            btn.setVisible(True)
            cur_scr = win.target_screen
            if cur_scr in ext_screens and len(ext_screens) > 1:
                cur_pos = ext_screens.index(cur_scr)
                nxt_cycle = ext_screens[(cur_pos + 1) % len(ext_screens)]
                win.btn_next_scr.setText(f"↗ {nxt_cycle.name() or 'Next'}")
                if cur_pos < len(ext_screens) - 1:
                    nxt = ext_screens[cur_pos + 1]
                    n_num = screens.index(nxt) + 1
                    btn.setText(f"↗ {nxt.name() or f'Mon {n_num}'}")
                    btn.setToolTip(f"Move this live tab to Monitor {n_num} ({nxt.name()})")
                else:
                    btn.setText("↙ Dock")
                    btn.setToolTip("Return this live tab to the primary laptop screen")
            else:
                btn.setText("↙ Dock")
                btn.setToolTip("Return this live tab to the primary laptop screen")

    def _popout_tab_to_screen(self, tab_widget, target_screen):
        screens = self._ordered_screens()
        if target_screen not in screens or len(screens) <= 1:
            return
        ext_screens = screens[1:]
        disp_num = screens.index(target_screen) + 1

        if tab_widget in self._popouts:
            self._popouts[tab_widget].snap_to_screen(target_screen, disp_num, len(ext_screens) > 1)
            self._refresh_popout_buttons()
            return

        idx = self.tabs.indexOf(tab_widget)
        if idx <= 0:
            return
        title = self.tabs.tabText(idx) or "Portal"
        self._popout_titles[tab_widget] = title
        self.tabs.removeTab(idx)

        win = PopoutTabWindow(self, tab_widget, target_screen)
        win.lbl_title.setText(title)
        win.setWindowTitle(title)
        tab_widget.setParent(win)
        win.body_lay.addWidget(tab_widget, 1)
        tab_widget.show()
        if hasattr(tab_widget, "view"):
            tab_widget.view.show()
        self._popouts[tab_widget] = win
        win.snap_to_screen(target_screen, disp_num, len(ext_screens) > 1)
        self._sync_chrome_visibility()
        self._refresh_popout_buttons()

    def _dock_tab(self, tab_widget):
        win = self._popouts.pop(tab_widget, None)
        title = self._popout_titles.pop(tab_widget, "Portal")
        if win is not None:
            win._skip_close_hook = True
            win.body_lay.removeWidget(tab_widget)
        if self.tabs.indexOf(tab_widget) == -1:
            idx = self.tabs.addTab(tab_widget, title)
            self.tabs.setCurrentIndex(idx)
            tab_widget.show()
            if hasattr(tab_widget, "view"):
                tab_widget.view.setZoomFactor(getattr(self, "_auto_zoom", 1.0))
                tab_widget.view.show()
                tab_widget.view.update()
        if win is not None:
            win.close()
            win.deleteLater()
        self.tabs.tabBar().show()
        self._sync_chrome_visibility()
        self._refresh_popout_buttons()

    def _toggle_tab_popout(self, tab_widget):
        screens = self._ordered_screens()
        ext_screens = screens[1:]
        if not ext_screens:
            return
        if tab_widget in self._popouts:
            cur_scr = self._popouts[tab_widget].target_screen
            if cur_scr in ext_screens:
                cur_pos = ext_screens.index(cur_scr)
                if cur_pos < len(ext_screens) - 1:
                    self._popout_tab_to_screen(tab_widget, ext_screens[cur_pos + 1])
                    return
            self._dock_tab(tab_widget)
        else:
            self._popout_tab_to_screen(tab_widget, self._pick_free_ext_screen(ext_screens))

    def _cycle_tab_screen(self, tab_widget):
        screens = self._ordered_screens()
        ext_screens = screens[1:]
        if len(ext_screens) < 2 or tab_widget not in self._popouts:
            return
        cur_scr = self._popouts[tab_widget].target_screen
        cur_pos = ext_screens.index(cur_scr) if cur_scr in ext_screens else -1
        nxt = ext_screens[(cur_pos + 1) % len(ext_screens)]
        self._popout_tab_to_screen(tab_widget, nxt)

    def _close_popout_tab(self, tab_widget):
        win = self._popouts.pop(tab_widget, None)
        self._popout_titles.pop(tab_widget, None)
        if win is not None:
            win._skip_close_hook = True
            win.body_lay.removeWidget(tab_widget)
            tab_widget.setParent(None)
            win.close()
            win.deleteLater()
        if hasattr(tab_widget, "view"):
            try:
                tab_widget.view.stop()
            except Exception:
                pass
        if hasattr(tab_widget, "page"):
            try:
                tab_widget.page.deleteLater()
            except Exception:
                pass
        tab_widget.deleteLater()
        self._sync_chrome_visibility()
        self._refresh_popout_buttons()

    def _close_all_popouts(self):
        for w in list(self._popouts.keys()):
            self._close_popout_tab(w)

    def _load_chrome_handoff_hosts(self):
        conf = "/etc/iu-os/chrome_handoff_hosts.conf"
        try:
            st = os.stat(conf)
        except OSError:
            return ()
        cache = getattr(self, "_chrome_hosts_cache", None)
        if cache and cache[0] == st.st_mtime:
            return cache[1]
        hosts = []
        try:
            with open(conf, encoding="utf-8") as f:
                for ln in f:
                    ln = ln.split("#", 1)[0].strip().lower().lstrip(".")
                    if ln:
                        hosts.append(ln)
        except OSError:
            return ()
        res = tuple(hosts)
        self._chrome_hosts_cache = (st.st_mtime, res)
        return res

    def _maybe_auto_handoff_chrome(self, tab_widget, qurl):
        if self.on_login_page or getattr(tab_widget, "is_crm", False) or getattr(tab_widget, "_chrome_handed_off", False):
            return
        if qurl.scheme().lower() not in ("http", "https"):
            return
        host = qurl.host().lower()
        if not host:
            return
        for pat in self._load_chrome_handoff_hosts():
            if host == pat or host.endswith("." + pat):
                self._open_tab_in_chrome(tab_widget, explicit_url=qurl)
                return

    def _open_tab_in_chrome(self, tab_widget, explicit_url=None):
        if getattr(tab_widget, "is_crm", False) or getattr(tab_widget, "_chrome_handed_off", False):
            return
        chrome_bin = "/usr/bin/google-chrome-stable"
        if not (os.path.isfile(chrome_bin) and os.access(chrome_bin, os.X_OK)):
            return
        qurl = explicit_url if explicit_url is not None else tab_widget.view.url()
        if qurl.scheme().lower() not in ("http", "https") or not qurl.host():
            return
        screens = self._ordered_screens()
        if not screens:
            return
        if tab_widget in self._popouts:
            target_scr = self._popouts[tab_widget].target_screen
        elif len(screens) > 1:
            target_scr = self._pick_free_ext_screen(screens[1:])
        else:
            target_scr = screens[0]
        geo = target_scr.availableGeometry()
        profile_dir = os.path.expanduser("~/.local/share/iu_chrome_ext")
        os.makedirs(profile_dir, exist_ok=True)

        before_wids = set()
        try:
            out = subprocess.check_output(["wmctrl", "-l"], text=True, timeout=2)
            for ln in out.splitlines():
                parts = ln.split()
                if parts:
                    before_wids.add(parts[0].lower())
        except Exception:
            pass

        env = {k: v for k, v in os.environ.items() if not k.startswith("QTWEBENGINE_")}
        cmd = [
            chrome_bin,
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-session-crashed-bubble",
            "--password-store=basic",
            f"--window-position={geo.x()},{geo.y()}",
            f"--window-size={geo.width()},{geo.height()}",
            f"--app={qurl.toString()}",
        ]
        try:
            subprocess.Popen(
                cmd,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception as e:
            sys.stderr.write(f"[iu_browser] Chrome handoff failed: {e}\n")
            return

        tab_widget._chrome_handed_off = True
        x, y, w, h = geo.x(), geo.y(), geo.width(), geo.height()

        def _place():
            deadline = time.time() + 10.0
            while time.time() < deadline:
                time.sleep(0.25)
                try:
                    out = subprocess.check_output(["wmctrl", "-lx"], text=True, timeout=2)
                except Exception:
                    continue
                for ln in out.splitlines():
                    parts = ln.split()
                    if len(parts) < 3:
                        continue
                    wid = parts[0]
                    if wid.lower() in before_wids:
                        continue
                    if "google-chrome" in parts[2].lower() or "chrome" in parts[2].lower():
                        subprocess.run(
                            ["wmctrl", "-i", "-r", wid, "-b", "remove,maximized_vert,maximized_horz"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2,
                        )
                        subprocess.run(
                            ["wmctrl", "-i", "-r", wid, "-e", f"0,{x},{y},{w},{h}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2,
                        )
                        time.sleep(0.15)
                        try:
                            subprocess.run(
                                ["wmctrl", "-i", "-r", wid, "-b", "add,maximized_vert,maximized_horz"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2,
                            )
                            # Re-assert after Chrome finishes mapping/restoring bounds (prevents y=12 behind tint2)
                            for _delay in (0.5, 0.8):
                                time.sleep(_delay)
                                subprocess.run(
                                    ["wmctrl", "-i", "-r", wid, "-b", "add,maximized_vert,maximized_horz"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2,
                                )
                        except Exception:
                            pass
                        return

        threading.Thread(target=_place, daemon=True).start()

        def _cleanup_qt_tab():
            if tab_widget in self._popouts:
                self._close_popout_tab(tab_widget)
            else:
                idx = self.tabs.indexOf(tab_widget)
                if idx > 0:
                    self._close_tab(idx)

        QTimer.singleShot(150, _cleanup_qt_tab)

    def _close_all_chrome_ext(self):
        import signal
        marker = f"--user-data-dir={os.path.expanduser('~/.local/share/iu_chrome_ext')}".encode("utf-8")
        my_pid = os.getpid()
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            pid = int(entry)
            if pid == my_pid:
                continue
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    raw = f.read()
                if marker in raw and b"--type=" not in raw:
                    os.kill(pid, signal.SIGTERM)
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue

    def _sync_all_screens(self):
        self._fit_to_active_screen()
        screens = self._ordered_screens()
        ext_screens = screens[1:]
        for w, win in list(self._popouts.items()):
            if win.target_screen not in screens or len(screens) <= 1:
                self._dock_tab(w)
            else:
                disp_num = screens.index(win.target_screen) + 1
                win.snap_to_screen(win.target_screen, disp_num, len(ext_screens) > 1)
        self._refresh_popout_buttons()

    def _fit_to_active_screen(self):
        sim = os.environ.get("IU_SIMULATE_RES", "").strip()
        if sim and "x" in sim:
            sw, sh = map(int, sim.lower().split("x", 1))
            primary = QGuiApplication.primaryScreen()
            pgeo = primary.availableGeometry() if primary else None
            x = pgeo.x() + max(0, (pgeo.width() - sw) // 2) if pgeo else 40
            y = pgeo.y() + max(0, (pgeo.height() - sh) // 2) if pgeo else 40
            self.setGeometry(x, y, sw, sh)
            self._auto_zoom = self._compute_zoom_for_geometry(sw, sh)
            self._apply_zoom_to_all_tabs()
            return

        screens = self._ordered_screens()
        if not screens:
            return
        self.btn_switch_screen.setVisible(len(screens) > 1)
        self.btn_switch_screen.setToolTip(
            "Move entire browser window to next screen (use ↗ button inside a tab to move just that tab)"
        )
        if self._screen_idx >= len(screens):
            self._screen_idx = 0
        scr = screens[self._screen_idx]
        geo = scr.availableGeometry()
        if self.windowHandle():
            self.windowHandle().setScreen(scr)
        self.setGeometry(geo)
        self._auto_zoom = self._compute_zoom_for_geometry(geo.width(), geo.height())
        self._apply_zoom_to_all_tabs()
        self._refresh_popout_buttons()

    def _cycle_screen(self):
        screens = self._ordered_screens()
        if len(screens) > 1:
            self._screen_idx = (self._screen_idx + 1) % len(screens)
            self._fit_to_active_screen()

    def _on_screens_changed(self, *_args):
        QTimer.singleShot(250, self._sync_all_screens)

    def _on_cookie_added(self, cookie):
        try:
            dom = cookie.domain().lstrip(".")
            if CRM_HOST in dom:
                name = bytes(cookie.name()).decode("utf-8", errors="ignore")
                val = bytes(cookie.value()).decode("utf-8", errors="ignore")
                self._crm_cookies[name] = val
        except Exception:
            pass

    def _on_cookie_removed(self, cookie):
        try:
            name = bytes(cookie.name()).decode("utf-8", errors="ignore")
            self._crm_cookies.pop(name, None)
        except Exception:
            pass

    def _cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self._crm_cookies.items())

    def _sync_crm_context(self):
        if self.on_login_page:
            self.current_username = ""
            self.active_client = None
            return
        self.crm_tab.page.runJavaScript(
            "JSON.stringify(window.__IU_CONTEXT__ || null)",
            self._on_crm_context_payload,
        )

    def _on_crm_context_payload(self, raw):
        if not raw:
            return
        try:
            ctx = json.loads(raw) if isinstance(raw, str) else raw
            if not isinstance(ctx, dict):
                return
            self.current_username = (ctx.get("username") or "").strip()
            self.current_full_name = (ctx.get("full_name") or "").strip()
            self.active_client = ctx.get("active_client")
            u_disp = self.current_username or "Guest"
            c_disp = self.active_client.get("client_label") if isinstance(self.active_client, dict) else "No Client Open"
            self.lbl_ctx_badge.setText(f"👤 {u_disp}  •  🎯 {c_disp[:34]}")
        except Exception:
            pass

    def _show_toast(self, msg: str, color: str = "#38bdf8", auto_hide_ms: int = 8000):
        self._dl_hide_timer.stop()
        self._dl_label.setStyleSheet(f"color:{color}; font-weight:bold; font-size:11.5px; border:none;")
        self._dl_label.setText(msg)
        self.statusBar().show()
        if auto_hide_ms > 0:
            self._dl_hide_timer.start(auto_hide_ms)

    def _toggle_downloads_tray(self):
        if self._dl_tray.isVisible():
            self._dl_tray.hide()
        else:
            self._rebuild_downloads_tray()
            self._dl_tray.show()

    def _open_user_vault_dialog(self):
        if not self.current_username:
            QMessageBox.information(self, "Portal Vault", "Log into CorePoint CRM first so your personal portal vault is active.")
            return
        entries = _list_user_vault_hosts(self.current_username)
        if not entries:
            QMessageBox.information(
                self,
                f"Portal Vault ({self.current_username})",
                "No saved external portal logins for your user yet.\nLog into any external gateway once and IU-Browser will save & auto-login for you.",
            )
            return
        lines = [f"• {host}  →  {login_u}" for host, login_u in entries]
        msg = (
            f"Saved External Portal Logins for @{self.current_username}:\n\n"
            + "\n".join(lines)
            + "\n\nClick 'Clear My Vault' if you need to reset your saved portal passwords."
        )
        box = QMessageBox(self)
        box.setWindowTitle(f"🔑 User Portal Vault (@{self.current_username})")
        box.setText(msg)
        btn_clear = box.addButton("Clear My Vault", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Close", QMessageBox.ButtonRole.AcceptRole)
        box.exec()
        if box.clickedButton() == btn_clear:
            for host, _ in entries:
                _delete_user_vault_host(self.current_username, host)
            self._show_toast(f"🔑 Cleared saved portal logins for @{self.current_username}", "#fbbf24", 5000)

    def _arm_attachment_and_trigger(self, file_path: str):
        self._armed_attach_file = file_path
        QGuiApplication.clipboard().setText(file_path)
        self._show_toast(
            f"📎 Armed {os.path.basename(file_path)} — click 'Choose File / Upload' on any portal tab to attach automatically!",
            "#38bdf8",
            auto_hide_ms=12000,
        )
        cur = self.tabs.currentWidget()
        if hasattr(cur, "page"):
            cur.page.runJavaScript(
                """(() => { const inp = Array.from(document.querySelectorAll('input[type="file"]')).find(el => !el.disabled); if (inp) inp.click(); })();"""
            )

    def _view_downloaded_file(self, file_path: str):
        if not os.path.exists(file_path):
            return
        if file_path.lower().endswith((".pdf", ".png", ".jpg", ".jpeg", ".gif", ".txt", ".html", ".csv")):
            self.open_external_tab(url=QUrl.fromLocalFile(file_path).toString(), show_search_bar=False)
        else:
            subprocess.Popen(["xdg-open", file_path])

    def _relink_download_item(self, idx: int, combo: QComboBox):
        if idx < 0 or idx >= len(self._downloads_history):
            return
        item = self._downloads_history[idx]
        doc_id = item.get("doc_id")
        cdata = combo.currentData()
        if not doc_id or not cdata:
            return
        ctype, cid, clabel = cdata
        cookie_hdr = self._cookie_header()

        def worker():
            try:
                payload = json.dumps({"doc_id": doc_id, "client_type": ctype, "client_id": cid}).encode("utf-8")
                req = urllib.request.Request(
                    f"{CRM_ORIGIN.rstrip('/')}/api/v1/client-documents/relink",
                    data=payload,
                    method="POST",
                )
                req.add_header("Content-Type", "application/json")
                if cookie_hdr:
                    req.add_header("Cookie", cookie_hdr)
                with urllib.request.urlopen(req, timeout=20) as resp:
                    res = json.loads(resp.read().decode("utf-8"))
                if res.get("success"):
                    res["client_label"] = clabel
                    self.storjSyncCompleted.emit(idx, res)
            except Exception as e:
                self.storjSyncCompleted.emit(idx, {"success": False, "error": str(e)})

        threading.Thread(target=worker, daemon=True).start()

    def _rebuild_downloads_tray(self):
        while self._dl_list_lay.count() > 1:
            child = self._dl_list_lay.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        self.btn_downloads_tray.setText(f"📥 Downloads ({len(self._downloads_history)})")
        if not self._downloads_history:
            empty = QLabel("No files downloaded in this session yet.")
            empty.setStyleSheet("color:#64748b; font-size:11px; padding:8px;")
            self._dl_list_lay.insertWidget(0, empty)
            return

        for idx, item in enumerate(self._downloads_history):
            row = QFrame()
            row.setStyleSheet("background:#020612; border:1px solid rgba(0,136,255,0.35); border-radius:5px; padding:4px;")
            rlay = QHBoxLayout(row)
            rlay.setContentsMargins(8, 4, 8, 4)
            rlay.setSpacing(8)

            st_color = "#10b981" if item.get("storj_status") == "SYNCED" else "#f59e0b"
            meta_txt = (
                f"📄 {item['fname']}  •  {item['when']}  •  "
                f"Client: {item.get('client_label', 'Unlinked')}  •  "
                f"Storj: {item.get('storj_status', 'SYNCING...')}"
            )
            lbl = QLabel(meta_txt)
            lbl.setStyleSheet(f"color:{st_color}; font-size:11px; font-weight:bold; border:none;")
            rlay.addWidget(lbl, 1)

            btn_view = QPushButton("👁 View")
            btn_view.setStyleSheet(
                "QPushButton { background:#0f172a; color:#38bdf8; border:1px solid #0088ff; border-radius:4px; padding:3px 8px; font-size:10.5px; font-weight:bold; }"
            )
            btn_view.clicked.connect(lambda _=False, fp=item["path"]: self._view_downloaded_file(fp))
            rlay.addWidget(btn_view)

            btn_att = QPushButton("📎 Attach")
            btn_att.setStyleSheet(
                "QPushButton { background:#052e16; color:#10b981; border:1px solid #10b981; border-radius:4px; padding:3px 8px; font-size:10.5px; font-weight:bold; }"
            )
            btn_att.clicked.connect(lambda _=False, fp=item["path"]: self._arm_attachment_and_trigger(fp))
            rlay.addWidget(btn_att)

            if item.get("doc_id") and item.get("client_options"):
                combo = QComboBox()
                combo.setStyleSheet("background:#01040c; color:#e2e8f0; border:1px solid #334155; padding:2px 6px; font-size:10px;")
                for opt in item["client_options"]:
                    combo.addItem(opt["label"], (opt["client_type"], opt["client_id"], opt["label"]))
                btn_link = QPushButton("🔗 Link")
                btn_link.setStyleSheet(
                    "QPushButton { background:#1e1b4b; color:#a5b4fc; border:1px solid #6366f1; border-radius:4px; padding:3px 7px; font-size:10px; font-weight:bold; }"
                )
                btn_link.clicked.connect(lambda _=False, i=idx, c=combo: self._relink_download_item(i, c))
                rlay.addWidget(combo)
                rlay.addWidget(btn_link)

            self._dl_list_lay.insertWidget(idx, row)

    def _on_storj_sync_completed(self, idx: int, res: dict):
        if 0 <= idx < len(self._downloads_history):
            item = self._downloads_history[idx]
            if res.get("success"):
                item["doc_id"] = res.get("doc_id")
                item["client_label"] = res.get("client_label", item.get("client_label"))
                item["storj_status"] = res.get("storj_status", "SYNCED")
                item["when_sent_to_storj"] = res.get("when_sent_to_storj", "")
                self._show_toast(
                    f"☁️ Storj Synced: {item['fname']} → {item['client_label']} ({item['when_sent_to_storj']})",
                    "#10b981",
                    auto_hide_ms=9000,
                )
            else:
                item["storj_status"] = "LOCAL_ONLY"
                self._show_toast(
                    f"✓ Saved locally ({item['fname']}) — log into CRM to link client & Storj",
                    "#f59e0b",
                    auto_hide_ms=8000,
                )
            self._rebuild_downloads_tray()

    def _upload_download_to_storj_async(self, idx: int, file_path: str, source_url: str, when_dl: str):
        cookie_hdr = self._cookie_header()
        active_c = self.active_client if isinstance(self.active_client, dict) else {}
        fields = {
            "client_type": active_c.get("client_type") or "UNLINKED",
            "client_id": str(active_c.get("client_id") or ""),
            "source_url": source_url,
            "when_downloaded": when_dl,
            "workstation": socket.gethostname(),
            "how_method": "IU_BROWSER_PORTAL_DOWNLOAD",
        }

        def worker():
            try:
                res = _post_multipart_with_cookies(
                    f"{CRM_ORIGIN.rstrip('/')}/api/v1/client-documents/ingest",
                    fields,
                    file_path,
                    cookie_hdr,
                )
                if not fields["client_id"]:
                    try:
                        sreq = urllib.request.Request(f"{CRM_ORIGIN.rstrip('/')}/api/v1/client-documents/search-clients")
                        if cookie_hdr:
                            sreq.add_header("Cookie", cookie_hdr)
                        with urllib.request.urlopen(sreq, timeout=10) as sresp:
                            sdata = json.loads(sresp.read().decode("utf-8"))
                            if sdata.get("success") and 0 <= idx < len(self._downloads_history):
                                self._downloads_history[idx]["client_options"] = sdata.get("clients", [])
                    except Exception:
                        pass
                self.storjSyncCompleted.emit(idx, res)
            except Exception as e:
                self.storjSyncCompleted.emit(idx, {"success": False, "error": str(e)})

        threading.Thread(target=worker, daemon=True).start()

    def _export_tab_to_pdf(self, tab):
        dl_dir = os.path.expanduser("~/Downloads")
        os.makedirs(dl_dir, exist_ok=True)
        host = (tab.view.url().host() or "portal").replace(".", "_")
        sast_tz = datetime.timezone(datetime.timedelta(hours=2))
        now_sast = datetime.datetime.now(sast_tz)
        fname = f"{host}_{now_sast.strftime('%Y%m%d_%H%M%S')}.pdf"
        full_path = os.path.join(dl_dir, fname)
        source_url = tab.view.url().toString()
        when_dl = now_sast.strftime("%Y-%m-%d %H:%M:%S SAST")
        self._show_toast(f"⬇ Exporting {fname}...", "#38bdf8", auto_hide_ms=0)

        def _on_pdf_saved(_path):
            if not os.path.exists(full_path):
                self._show_toast(f"✕ Failed to export {fname}", "#f87171", auto_hide_ms=8000)
                return
            c_lbl = (
                self.active_client.get("client_label")
                if isinstance(self.active_client, dict)
                else "Unlinked (Click Link)"
            )
            entry = {
                "fname": fname,
                "path": full_path,
                "source_url": source_url,
                "when": when_dl,
                "client_label": c_lbl,
                "storj_status": "SYNCING...",
                "doc_id": None,
                "client_options": [],
            }
            self._downloads_history.insert(0, entry)
            self._rebuild_downloads_tray()
            self._show_toast(f"✓ Saved {fname} → Syncing to Storj ({c_lbl})...", "#10b981", auto_hide_ms=8000)
            self._upload_download_to_storj_async(0, full_path, source_url, when_dl)

        try:
            tab.page.pdfPrintingFinished.disconnect()
        except Exception:
            pass
        tab.page.pdfPrintingFinished.connect(lambda p, ok: _on_pdf_saved(p) if ok else None)
        tab.page.printToPdf(full_path)

    def _handle_download(self, download):
        self._active_downloads.append(download)
        dl_dir = os.path.expanduser("~/Downloads")
        os.makedirs(dl_dir, exist_ok=True)

        raw_name = (download.downloadFileName() or "").strip()
        mime = (download.mimeType() or "").lower()
        ext_map = {
            "application/pdf": ".pdf",
            "text/csv": ".csv",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
            "application/vnd.ms-excel": ".xls",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
        }
        if not raw_name or raw_name == "download":
            raw_name = f"finwise_doc_{int(time.time())}"
        if "." not in os.path.basename(raw_name) and mime in ext_map:
            raw_name += ext_map[mime]

        fname = os.path.basename(raw_name)
        download.setDownloadDirectory(dl_dir)
        download.setDownloadFileName(fname)
        source_url = download.url().toString()

        # Close blank popup tabs spawned solely to trigger a blob:/attachment download
        cur_idx = self.tabs.currentIndex()
        if cur_idx > 0:
            cur_tab = self.tabs.widget(cur_idx)
            if hasattr(cur_tab, "view") and cur_tab.view.url().toString() in ("", "about:blank"):
                QTimer.singleShot(1200, lambda i=cur_idx: self._close_tab(i) if i < self.tabs.count() else None)

        self._show_toast(f"⬇ Downloading {fname}...", "#38bdf8", auto_hide_ms=0)

        def on_progress():
            rec = download.receivedBytes()
            tot = download.totalBytes()
            if tot > 0:
                pct = int((rec / tot) * 100)
                self._dl_label.setText(f"⬇ Downloading {fname} ({pct}%)...")
            else:
                self._dl_label.setText(f"⬇ Downloading {fname} ({rec // 1024} KB)...")

        def on_state(state):
            if state == QWebEngineDownloadRequest.DownloadState.DownloadCompleted:
                if download in self._active_downloads:
                    self._active_downloads.remove(download)
                full_path = os.path.join(dl_dir, fname)
                sast_tz = datetime.timezone(datetime.timedelta(hours=2))
                when_dl = datetime.datetime.now(sast_tz).strftime("%Y-%m-%d %H:%M:%S SAST")
                c_lbl = (
                    self.active_client.get("client_label")
                    if isinstance(self.active_client, dict)
                    else "Unlinked (Click Link)"
                )
                entry = {
                    "fname": fname,
                    "path": full_path,
                    "source_url": source_url,
                    "when": when_dl,
                    "client_label": c_lbl,
                    "storj_status": "SYNCING...",
                    "doc_id": None,
                    "client_options": [],
                }
                self._downloads_history.insert(0, entry)
                self._rebuild_downloads_tray()
                self._show_toast(
                    f"✓ Saved {fname} → Syncing to Storj ({c_lbl})...",
                    "#10b981",
                    auto_hide_ms=8000,
                )
                self._upload_download_to_storj_async(0, full_path, source_url, when_dl)
            elif state in (
                QWebEngineDownloadRequest.DownloadState.DownloadCancelled,
                QWebEngineDownloadRequest.DownloadState.DownloadInterrupted,
            ):
                if download in self._active_downloads:
                    self._active_downloads.remove(download)
                self._show_toast(f"✕ Download failed: {fname}", "#f87171", auto_hide_ms=8000)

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
        self.tabs.setCornerWidget(self._corner_box, Qt.Corner.TopRightCorner)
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
                self._close_all_popouts()
                self._close_all_chrome_ext()
                self.tabs.tabBar().hide()
                self.btn_new_search.hide()
                local_maint = "/opt/iu-os/maintenance.html"
                if os.path.isfile(local_maint):
                    self.crm_tab.view.setUrl(QUrl("file://" + local_maint))
                else:
                    self.crm_tab.view.setUrl(QUrl(CRM_ORIGIN.rstrip("/") + "/locked"))
            return
        elif ("/locked" in self.crm_tab.view.url().path().lower()) or ("maintenance.html" in self.crm_tab.view.url().path().lower()):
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
            for w in list(self._popouts.keys()):
                if getattr(w, "show_search_bar", False):
                    self._close_popout_tab(w)
        self._sync_chrome_visibility()

    def open_external_tab(self, url=None, show_search_bar=False):
        tab = SovereignTab(self.profile, self, is_crm=False, show_search_bar=show_search_bar)
        tab.view.setZoomFactor(getattr(self, "_auto_zoom", 1.0))
        idx = self.tabs.addTab(tab, "External Portal")
        self.tabs.setCurrentIndex(idx)
        self.tabs.tabBar().show()
        self._refresh_popout_buttons()
        tab.view.titleChanged.connect(lambda t, w=tab: self._update_tab_title(w, t))
        tab.view.urlChanged.connect(lambda u, w=tab: self._maybe_auto_handoff_chrome(w, u))
        if url:
            tab.view.setUrl(QUrl(url) if isinstance(url, str) else url)
        return tab.page

    def open_search_tab(self):
        if self.current_role not in SEARCH_ALLOWED_ROLES or self.on_login_page:
            return
        tab = SovereignTab(self.profile, self, is_crm=False, show_search_bar=True)
        idx = self.tabs.addTab(tab, "Web Search")
        self.tabs.setCurrentIndex(idx)
        self.tabs.tabBar().show()
        self._refresh_popout_buttons()
        tab.view.titleChanged.connect(lambda t, w=tab: self._update_tab_title(w, t))
        tab.view.setUrl(QUrl("https://www.google.com"))
        tab.url_bar.setFocus()

    def closeEvent(self, event):
        self._close_all_popouts()
        self._close_all_chrome_ext()
        super().closeEvent(event)

    def _update_tab_title(self, tab_widget, title):
        clean = (title or "Portal").replace(CRM_HOST, "CorePoint")[:24]
        if tab_widget in self._popouts:
            self._popout_titles[tab_widget] = clean
            win = self._popouts[tab_widget]
            win.lbl_title.setText(clean)
            win.setWindowTitle(clean)
            return
        idx = self.tabs.indexOf(tab_widget)
        if idx > 0:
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
    if "--disable-blink-features=AutomationControlled" not in " ".join(sys.argv):
        sys.argv.append("--disable-blink-features=AutomationControlled")
    app = QApplication(sys.argv)
    win = SovereignBrowser()
    sys.exit(app.exec())
