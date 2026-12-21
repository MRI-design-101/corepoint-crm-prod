#!/usr/bin/env python3
import json
import os
import socket
import sys
import time
import urllib.request
from pathlib import Path
from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtWebEngineCore import QWebEngineDownloadRequest, QWebEnginePage, QWebEngineProfile
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QHeaderView, QLabel, QMainWindow,
    QMessageBox, QPushButton, QSplitter, QStackedWidget, QTableWidget,
    QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

C2_BASE = os.environ.get("IU_C2_URL", "https://cps-cws.intellisored.com")
FINWISE_URL = os.environ.get("IU_FINWISE_URL", "https://www.finwise.biz/FinwiseV2/Account/Login")
VAULT_ROOT = Path("/opt/iu-os/vault_tree")
API_KEY_FILE = Path("/etc/iu-os/vault_api.key")
AGENT_USER = os.environ.get("USER", "admin")
HOSTNAME = socket.gethostname()

DARK_QSS = """
QMainWindow, QWidget { background-color: #060b14; color: #e2e8f0; font-family: 'DejaVu Sans', sans-serif; }
QFrame#sidebar { background-color: #0f172a; border-right: 1px solid #1e293b; }
QPushButton.navBtn {
    background-color: #1e293b; color: #e2e8f0; border: 1px solid #334155;
    border-radius: 6px; padding: 10px 8px; font-weight: bold; text-align: left;
}
QPushButton.navBtn:hover { background-color: #0284c7; border-color: #38bdf8; color: #ffffff; }
QTreeWidget, QTableWidget {
    background-color: #0b1120; color: #e2e8f0; border: 1px solid #1e293b;
    alternate-background-color: #0f172a; selection-background-color: #0369a1;
}
QHeaderView::section { background-color: #0f172a; color: #38bdf8; border: 1px solid #1e293b; padding: 6px; font-weight: bold; }
QLabel#statusBar { background-color: #0f172a; color: #38bdf8; padding: 6px 12px; border-top: 1px solid #1e293b; font-size: 12px; }
"""


def _auth_headers(extra=None):
    hdrs = {}
    if API_KEY_FILE.exists():
        hdrs["X-IU-Vault-Key"] = API_KEY_FILE.read_text(encoding="utf-8").strip()
    if extra:
        hdrs.update(extra)
    return hdrs


def sync_stubs_from_c2():
    try:
        req = urllib.request.Request(f"{C2_BASE}/api/v1/vault/stubs", headers=_auth_headers())
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode("utf-8"))
        for item in data.get("stubs", []):
            folder = VAULT_ROOT / item["folder_path"]
            folder.mkdir(parents=True, exist_ok=True)
            (folder / item["stub_filename"]).write_text(json.dumps(item["stub"], indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


def upload_bytes_direct_to_c2(file_path: Path, folder_path: str = "01_Finwise_Inbox") -> dict:
    boundary = f"----IUFORM{int(time.time() * 1000)}"
    raw = file_path.read_bytes()
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="folder_path"\r\n\r\n{folder_path}\r\n'
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="agent_username"\r\n\r\n{AGENT_USER}\r\n'
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8") + raw + f"\r\n--{boundary}--\r\n".encode("utf-8")

    req = urllib.request.Request(
        f"{C2_BASE}/api/v1/vault/upload",
        data=body,
        headers=_auth_headers({"Content-Type": f"multipart/form-data; boundary={boundary}"}),
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        res = json.loads(resp.read().decode("utf-8"))
    file_path.unlink(missing_ok=True)
    target_dir = VAULT_ROOT / folder_path
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / res["stub_filename"]).write_text(json.dumps(res["stub"], indent=2), encoding="utf-8")
    return res


class StudioApprovalWorker(QThread):
    status_msg = pyqtSignal(str)
    approved_url = pyqtSignal(str, str)
    failed = pyqtSignal(str)

    def __init__(self, stub: dict):
        super().__init__()
        self.stub = stub

    def run(self):
        try:
            payload = json.dumps({
                "vault_id": self.stub["vault_id"],
                "workstation": HOSTNAME,
                "agent_username": AGENT_USER,
                "action_type": "OPEN_STUDIO",
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{C2_BASE}/api/v1/vault/request",
                data=payload,
                headers=_auth_headers({"Content-Type": "application/json"}),
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8) as r:
                res = json.loads(r.read().decode("utf-8"))

            token = res.get("release_token")
            req_id = res["request_id"]
            if res.get("status") != "APPROVED":
                self.status_msg.emit(f"Waiting for root_iu approval (Req #{req_id})...")
                for _ in range(90):
                    time.sleep(2)
                    st_req = urllib.request.Request(f"{C2_BASE}/api/v1/vault/status/{req_id}", headers=_auth_headers())
                    with urllib.request.urlopen(st_req, timeout=6) as sr:
                        st = json.loads(sr.read().decode("utf-8"))
                    if st["status"] == "APPROVED":
                        token = st["release_token"]
                        break
                    if st["status"] in ("DENIED", "EXPIRED"):
                        self.failed.emit(f"Access {st['status']} by root_iu.")
                        return

            if not token:
                self.failed.emit("Approval request timed out.")
                return

            studio_url = f"{C2_BASE}/vault/studio/{self.stub['vault_id']}?access_token={token}"
            self.approved_url.emit(studio_url, self.stub["masked_label"])
        except Exception as exc:
            self.failed.emit(str(exc))


class IUWorkspaceV5(QMainWindow):
    def __init__(self, initial_stub_file: str = ""):
        super().__init__()
        self.setWindowTitle(f"IU OS Workspace v5 — {HOSTNAME}")
        self.resize(1366, 820)
        self.setStyleSheet(DARK_QSS)
        self.current_stubs = []
        self.worker = None

        profile_dir = str(Path.home() / ".local/share/iu_browser_v5")
        self.profile = QWebEngineProfile("iu_v5", self)
        self.profile.setPersistentStoragePath(profile_dir)
        self.profile.downloadRequested.connect(self.on_download_intercepted)

        root = QWidget()
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(185)
        s_lay = QVBoxLayout(sidebar)
        s_lay.setContentsMargins(10, 14, 10, 14)
        s_lay.setSpacing(8)

        brand = QLabel("IU OS v5\nLAPTOP VAULT")
        brand.setStyleSheet("color:#38bdf8; font-size:15px; font-weight:800; padding-bottom:8px;")
        s_lay.addWidget(brand)

        self.stack = QStackedWidget()

        self.crm_view = QWebEngineView()
        self.crm_view.setPage(QWebEnginePage(self.profile, self))
        self.crm_view.setUrl(QUrl(C2_BASE))

        self.finwise_view = QWebEngineView()
        self.finwise_view.setPage(QWebEnginePage(self.profile, self))
        self.finwise_view.setUrl(QUrl(FINWISE_URL))

        self.vault_panel = self._build_vault_explorer()

        self.studio_view = QWebEngineView()
        self.studio_view.setPage(QWebEnginePage(self.profile, self))

        for w in (self.crm_view, self.finwise_view, self.vault_panel, self.studio_view):
            self.stack.addWidget(w)

        for label, idx in [
            ("CorePoint CRM", 0),
            ("Finwise Portal", 1),
            (".intelligence Vault", 2),
            ("IU Doc Studio", 3),
        ]:
            btn = QPushButton(label)
            btn.setProperty("class", "navBtn")
            btn.clicked.connect(lambda _=False, i=idx: self.switch_tab(i))
            s_lay.addWidget(btn)

        s_lay.addStretch(1)
        sync_btn = QPushButton("Sync .intelligence")
        sync_btn.setProperty("class", "navBtn")
        sync_btn.clicked.connect(self.refresh_vault_tree)
        s_lay.addWidget(sync_btn)

        body.addWidget(sidebar)
        body.addWidget(self.stack, 1)
        outer.addLayout(body, 1)

        self.status_lbl = QLabel("IU Zero-Leak Mode Active — Raw files stream server-side only (.intelligence stubs local)")
        self.status_lbl.setObjectName("statusBar")
        outer.addWidget(self.status_lbl)

        self.setCentralWidget(root)
        self.refresh_vault_tree()

        if initial_stub_file and os.path.isfile(initial_stub_file):
            self.open_stub_path(Path(initial_stub_file))

    def switch_tab(self, idx: int):
        self.stack.setCurrentIndex(idx)
        if idx == 2:
            self.refresh_vault_tree()

    def _build_vault_explorer(self):
        panel = QWidget()
        lay = QVBoxLayout(panel)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabel("IU Workspace Tree (/opt/iu-os/vault_tree)")
        self.tree.itemClicked.connect(self.on_folder_clicked)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Masked File (.intelligence)", "Vault ID", "Format", "Security State"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.doubleClicked.connect(self.on_table_double_click)

        splitter.addWidget(self.tree)
        splitter.addWidget(self.table)
        splitter.setSizes([280, 820])
        lay.addWidget(splitter)
        return panel

    def refresh_vault_tree(self):
        ok = sync_stubs_from_c2()
        self.tree.clear()
        VAULT_ROOT.mkdir(parents=True, exist_ok=True)
        root_item = QTreeWidgetItem(self.tree, ["IU_Vault"])
        root_item.setData(0, Qt.ItemDataRole.UserRole, str(VAULT_ROOT))
        self._walk_tree(root_item, VAULT_ROOT)
        self.tree.expandAll()
        self.status_lbl.setText("Synced signed .intelligence stubs from C2" if ok else "Vault key missing or C2 offline")

    def _walk_tree(self, parent: QTreeWidgetItem, directory: Path):
        for entry in sorted(directory.iterdir()):
            if entry.is_dir():
                node = QTreeWidgetItem(parent, [entry.name])
                node.setData(0, Qt.ItemDataRole.UserRole, str(entry))
                self._walk_tree(node, entry)

    def on_folder_clicked(self, item: QTreeWidgetItem):
        folder = Path(item.data(0, Qt.ItemDataRole.UserRole))
        self.current_stubs = []
        self.table.setRowCount(0)
        for p in sorted(folder.glob("*.intelligence")):
            try:
                stub = json.loads(p.read_text(encoding="utf-8"))
                self.current_stubs.append(stub)
                row = self.table.rowCount()
                self.table.insertRow(row)
                self.table.setItem(row, 0, QTableWidgetItem(p.name))
                self.table.setItem(row, 1, QTableWidgetItem(stub.get("vault_id", "-")))
                self.table.setItem(row, 2, QTableWidgetItem(stub.get("orig_ext", ".doc")))
                self.table.setItem(row, 3, QTableWidgetItem("Zero-Leak Stream"))
            except Exception:
                continue

    def on_table_double_click(self):
        row = self.table.currentRow()
        if 0 <= row < len(self.current_stubs):
            self.launch_studio_for_stub(self.current_stubs[row])

    def open_stub_path(self, stub_path: Path):
        try:
            stub = json.loads(stub_path.read_text(encoding="utf-8"))
            self.launch_studio_for_stub(stub)
        except Exception as exc:
            QMessageBox.warning(self, "Invalid .intelligence Stub", str(exc))

    def launch_studio_for_stub(self, stub: dict):
        self.status_lbl.setText(f"Requesting IU Document Studio stream for {stub.get('masked_label')}...")
        self.worker = StudioApprovalWorker(stub)
        self.worker.status_msg.connect(self.status_lbl.setText)
        self.worker.approved_url.connect(self._open_studio_url)
        self.worker.failed.connect(lambda err: QMessageBox.warning(self, "IU Vault Gate", err))
        self.worker.start()

    def _open_studio_url(self, url: str, label: str):
        self.studio_view.setUrl(QUrl(url))
        self.stack.setCurrentIndex(3)
        self.status_lbl.setText(f"IU Document Studio Active: {label} (Server-Rendered · Zero Local Copy)")

    def on_download_intercepted(self, dl: QWebEngineDownloadRequest):
        ram_dir = Path(f"/run/user/{os.getuid()}/iu_ingest")
        ram_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        fname = dl.downloadFileName() or f"finwise_doc_{int(time.time())}.pdf"
        dl.setDownloadDirectory(str(ram_dir))
        dl.setDownloadFileName(fname)

        def on_done():
            if dl.state() == QWebEngineDownloadRequest.DownloadState.DownloadCompleted:
                try:
                    self.status_lbl.setText(f"Piping {fname} directly to C2 Vault API...")
                    res = upload_bytes_direct_to_c2(ram_dir / fname, "01_Finwise_Inbox")
                    self.refresh_vault_tree()
                    self.launch_studio_for_stub(res["stub"])
                except Exception as exc:
                    QMessageBox.warning(self, "Direct Vault Ingest Failed", str(exc))

        dl.isFinishedChanged.connect(on_done)
        dl.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    arg_stub = sys.argv[1] if len(sys.argv) > 1 else ""
    win = IUWorkspaceV5(initial_stub_file=arg_stub)
    win.show()
    sys.exit(app.exec())
