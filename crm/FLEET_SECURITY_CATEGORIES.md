# INTELLIGENCE UNCENSORED :: FLEET SECURITY CATEGORIES & ACCESS ARCHITECTURE

This file serves as the permanent, authoritative reference for fleet remote desktop monitoring, network geofencing, hardware serial mappings, and role-based permissions across all CorePoint Solutions & Intelligence Uncensored workstations.

---

## 1. Role & Device Access Matrix

### Tier 1: Agent Desktops (15 Workstations · `cWPs-IU-Desk-*`)
- **Role**: Pure Target Screens (Floor operations and client servicing).
- **Inbound RustDesk Password**: `IU_Desk_View2026!`
- **Outbound Remote Viewing**: Disabled.
- **Viewable By**:
  - Floor Managers, Laptops, Leadgens, and Closers *(MANDATORY DIRECTOR APPROVAL REQUIRED)*.
  - Directors (Tashreeq & Faiyaz) *(DIRECT)*.
  - Root (`root_iu` / C2) *(DIRECT)*.

### Tier 2: Operator Laptops (8 Units · `cWPs-IU-Lap-*`) + Leadgens & Closers
- **Role**: Field Workstations, Floor Managers, Closers, and Lead Generation Agents.
- **Viewing Scope**: **Desktops ONLY** (15 units).
- **Approval Gate**: **MANDATORY DIRECTOR APPROVAL REQUIRED**.
  - Must submit an operational justification via CorePoint CRM (`/api/v1/remote_screens/request`).
  - Without approval from Directors (Tashreeq or Faiyaz), all desktop credentials remain locked (`can_connect = false`, passwords withheld).
  - Once approved, access is granted for the approved duration (4 hours or all-day).
- **Peer Isolation**:
  - Laptops and agents **CANNOT** view any other Laptop.
  - Laptops and agents **CANNOT** view the Directors' Workstation.
- **Laptop Inbound Password**: `IU_Lap_Director2026!` *(Known strictly to Directors and Root; never exposed to operators)*.
- **Network Firewall**: Peer laptop IPs are blocked in UFW from connecting to RustDesk ports `21118/tcp` and `21116/udp`.

### Tier 3: Directors (Tashreeq & Faiyaz · `DIRECTORS`)
- **Role**: Executive Fleet Oversight & Authorization Authority.
- **Viewing Scope**: **Complete Fleet Visibility** (ALL 15 Desktops AND ALL 8 Laptops).
- **Approval Authority**: Can approve (4h / 12h) or reject remote access requests from Floor Managers, Leadgens, and Closers with 1 click.
- **Director Inbound Password**: `IU_Director_Root2026!` *(Known strictly to Root)*.
- **Anti-Snoop Fortress**: UFW drops all inbound connections from all fleet desktops and laptops. Only Root (C2 & A-BEAST) can connect.

### Tier 4: Root (`root_iu` · C2 `139.84.242.215` & `A-BEAST` `100.104.70.126`)
- **Role**: Sovereign Controller & Master Infrastructure Auditor.
- **Viewing Scope**: **Omnipresent 24/7 Access** across Desktops, Laptops, and Directors without requiring anyone's permission.
- **Root Desktop Defense**: **NO ONE IS ALLOWED TO RUSTDESK INTO ROOT DESKTOP**.
  - `rustdesk.service` is permanently **MASKED** to `/dev/null`.
  - UFW rules #1 and #2 explicitly **DENY** all incoming traffic on ports `21115:21119` (TCP & UDP) from all interfaces.
  - Inbound remote control configuration is disabled (`stop-service = 'Y'`, `allow-linux-headless = 'N'`).

---

## 2. Infrastructure & Network Configuration

- **Central RustDesk Server**:
  - Host: `139.84.242.215` (C2 Cloud Host)
  - Rendezvous (`hbbs`): `139.84.242.215:21116`
  - Relay (`hbbr`): `139.84.242.215:21117`
  - Public Key: `fb4gDbTrM5VLty4w5Zy3NfdGv2QrKo+7no1PBQVo42c=`
- **Web UI Controls**:
  - All screen monitoring controls are strictly **user-bound** in the CorePoint CRM left sidebar.
  - OS Taskbar (Tint2) remains clean (`panel_items = EEFEFEE:PP`) with zero remote control or search buttons.
  - Web Search (`🔍 WEB SEARCH`) is only visible to Floor Managers, Directors, and Root.
  - Closers and Leadgens have identical layouts without Web Search or Remote Screen Monitors.
- **Autonomous Fleet Sync**:
  - `iu-fleet-sync.service` runs continuously on C2 to auto-detect and configure any offline machine the moment it connects to the network.

---

## 3. Permanent Hardware to Operator Assignment Table

| Laptop Serial | Assigned Operator Name | CRM Username | Department / Tier | Tailscale IP | RustDesk ID |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **R90L7VCG** | **Saafiyah Abrahams** | `saafiyah.crm1.cp01` | CRM1 Specialist (Flagging / DOC) | `100.95.50.62` | `1551135756` |
| **5CG52120G5** | **Intisar Gabier** | `intisar.crm2.cp01` | CRM2 Triage (6-Day COB SLA) | `100.102.102.121` | `420612617` |
| **R90K3LQR** | **Aneeqah Johnson** | `aneeqah.crm3.cp01` | CRM3 Proposals (Budget / 17.2) | `100.114.46.18` | `362002614` |
| **PC0B3C1A** | **Darren Ohlsson** | `darren.tl.cp01` | Floor Team Lead (Sales Ops) | `100.87.226.101` | `498464394` |
| **R90L7VAW** | **Fadia Sassman** | `fadia.admin.cw03` | CWS Administrator (Mediation) | `100.113.144.90` | `1868250075` |
| **5CG7401Y64** | **Taryn Robyn Bloys** | `taryn.admin.cw02` | CWS Administrator (Removals) | `100.127.174.45` | `250650160` |
| **5CG71130TQ** | **Leethan Dlablehleli** | `leethan.admin.cw01` | CWS Administrator (Mediation) | `100.119.225.10` | `351276990` |
| **R90L7VCR** | **Management Reserve** | `spare` | Spare Operations Laptop | `100.123.182.45` | `363158107` |
