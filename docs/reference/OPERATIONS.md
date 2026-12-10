# 正式維運（僅部署／維運任務讀取）

## 安全與完成條件

- 先確認正式主機 checkout、branch、工作樹、備份與可回復版本；只用 Django base＋prod compose。
- 應用更新不得任意重啟 PostgreSQL、Redis 或同機其他服務。Web port 只綁 loopback，由 Cloudflare Tunnel 對外 HTTPS。
- Django web／workers 使用非 superuser DB app role；管理角色只供初始化、維護與備份，不把管理帳密給 application containers。
- 金鑰以環境或唯讀 secret mount 提供，不進 image／Git／log。
- 完成需 compose health、workers、本機和公開 `/health/`、至少一個登入後关键流程；僅容器 Up 不算。
- migration、儲存或重大財務異動前備份；還原步驟必須可操作，不用 `docker compose down` 或破壞性 Git 解決失敗。
- 下列流程移自 README；執行前核對目前腳本及實際部署。文件整理本身不授權重啟或部署。

## 主機與連線

- 正式主機 SSH：`ssh -i "<SSH 金鑰>" -o IdentitiesOnly=yes -o BatchMode=yes <正式主機別名> "<指令>"`；專案目錄 `/path/to/DMIS-next`（實際值記在本機，不放 repo）；僅限已授權維運。

## 正式部署

正式專案目錄為 `/path/to/DMIS-next`。第一次設定：

```bash
cp .env.django.example .env.django
# 設定獨立 secret、PostgreSQL 強密碼、正式網域與本機綁定 port
```

正式 `.env.django` 的 Web port 必須只綁 loopback：

```dotenv
DJANGO_PORT=19999
DJANGO_DEBUG=0
DJANGO_ENV=production
DJANGO_ALLOWED_HOSTS=dmis.example.com,localhost,127.0.0.1
DJANGO_CSRF_TRUSTED_ORIGINS=https://dmis.example.com
POSTGRES_DB=dmis
POSTGRES_USER=<管理角色>
POSTGRES_PASSWORD=請替換為資料庫管理角色強密碼
DJANGO_DB_USER=dmis_app
DJANGO_DB_PASSWORD=請替換為應用程式資料庫強密碼
```

`POSTGRES_USER`／`POSTGRES_PASSWORD` 是 PostgreSQL 管理角色，供資料庫初始化與備份；
Django 的一般連線只使用 `DJANGO_DB_USER`／`DJANGO_DB_PASSWORD`。初始化腳本會讓 app
role 成為該 database owner，但保持 `NOSUPERUSER`、`NOCREATEDB`、`NOCREATEROLE` 與
`NOREPLICATION`。既有 volume 補跑時只移交目前 database 的非系統物件，不會變更其他
database 或 tablespace 的所有權。Compose 會在 web 與三個 worker 內清空管理角色變數，
避免應用程式取得管理密碼。兩組帳密必須不同，且不得沿用範例文字。

`scripts/init_django_db.sh` 只會由 PostgreSQL 官方 image 在**全新資料 volume** 自動執行。
既有正式 volume 不會補跑；升級前須先完成可還原備份，再以既有管理角色在 DB container
內明確執行一次，確認 app role 建立成功後才切換 Django 連線：

```bash
docker compose -f docker-compose.django.yml \
  -f docker-compose.django.prod.yml exec -T db \
  bash /docker-entrypoint-initdb.d/10-dmis-app-role.sh
```

若 app role 已存在，初始化腳本不會替它輪替密碼；更換既有密碼須由資料庫管理者安排，
並同步更新 `DJANGO_DB_PASSWORD`。不要只改 `POSTGRES_PASSWORD` 就假設既有 volume 的管理
角色密碼已變更。

`19999` 是正式主機上的本機健康檢查入口（綁在 `tunnel-proxy`），不應直接暴露給區網或 Internet。正式使用者
只經 `https://dmis.example.com/` 與 Cloudflare Tunnel 進入；
`docker-compose.django.prod.yml` 的 `tunnel-proxy` 保留舊來源名稱 `odoo:8069`，轉送到
目前接流量的 `web-blue:8000` 或 `web-green:8000`（見下方「藍綠部署」）。Tunnel connector 固定使用 HTTP/2。
`deployment/nginx/tunnel-proxy.conf` 必須轉送 `Upgrade`／`Connection`，訂單草稿即時共編
（`/ws/orders/drafts/…`）才能建立 WebSocket；少了會回 404，畫面一直顯示重新連線。
`X-Forwarded-For` 只送 Cloudflare 覆寫的 `CF-Connecting-IP`（不可改回 `$proxy_add_x_forwarded_for`：
daphne 取最左邊的值，用戶端可偽造，登入節流就失效）。登入失敗：同帳號＋來源 5 次／15 分、同帳號不分來源
20 次／1 小時，各暫停 15 分鐘並在接流量那色的 web 日誌記 `login_account_locked`；急件解除：
`compose exec -T web python manage.py shell -c "from config.auth_views import clear_account_login_lock as c; c('帳號')"`。
正式站的 `web` 服務不接流量，只當管理指令容器：`compose exec -T web python manage.py …`
（systemd 排程、本文件的維運指令）照舊可用，image 與上線版本同一次建置。

查慢用的存取紀錄在 `/srv/dmis-data/dmis-next/logs/nginx/access.log`（容器外，部署重建不會消失）：
每行一筆 JSON，`rt` 是總耗時（含使用者上傳／下載），`urt` 是 Django 處理時間，`rid` 對應畫面上的
查修編號；只記路徑，不記查詢字串與來源 IP，`/health/` 不記。tunnel-proxy 每次啟動時把上一段改名
壓縮為 `access-日期.log.gz`，保留 30 天。Django 處理超過 3 秒的請求另記 `slow_request` 到 web 日誌。
500 錯誤在 web 日誌先有 `ERROR django.request` 完整 traceback，緊接著 `request_failed request_id=…`（對應查修編號）；
4xx 不記。`sales.*` 等 INFO 訊息經 root logger 輸出到同一日誌（T-398）。
不需要時移除 compose 的兩行掛載與 `tunnel-proxy.conf` 的 `access_log /var/log/dmis/…` 即回復。

Tunnel token 只存於 `secrets/cloudflare-tunnel.token`，檔案權限設為 `600`；不得提交
至 Git，也不得放進 `.env.django`。Google Vision 金鑰同樣只能以唯讀 secret mount
提供。

正式啟動與檢查：

```bash
docker compose -f docker-compose.django.yml \
  -f docker-compose.django.prod.yml up -d --build
docker compose -f docker-compose.django.yml \
  -f docker-compose.django.prod.yml ps
bash scripts/smoke_django.sh http://127.0.0.1:19999
docker compose -f docker-compose.django.yml \
  -f docker-compose.django.prod.yml exec -T web python manage.py check --deploy
curl --fail --silent --show-error https://dmis.example.com/health/
```

`/health/` 只回報 Web 與資料庫能否使用，不顯示版本、密碼或環境內容。部署完成不只
看容器是否 `Up`，還要確認本機與正式網域健康檢查、背景 workers，以及實際登入後的
關鍵頁面。

外部上線監測：UptimeRobot 免費版每 5 分鐘查正式網域的 `/health/`（HTTPS 關鍵字監測，關鍵字 `"ok": true`），
連續失敗時寄 Email 給使用者。帳號由使用者自己註冊與管理，不需改程式或主機設定；主機或網路整個斷線時
主機上的監測會一起掛掉，所以用外部服務（T-398）。停用時在 UptimeRobot 刪除該監測即可。

### 安全部署腳本（藍綠部署，零停機）

```bash
chmod +x scripts/deploy_django.sh scripts/deploy_web_bluegreen.sh scripts/backup_django_data.sh
./scripts/deploy_django.sh             # 部署 origin/main
./scripts/deploy_django.sh --rollback  # 秒退：切回上一色
```

`deploy_django.sh` 確認 branch、乾淨工作樹與 fast-forward，先備份 PostgreSQL 和媒體（部署前備份
只做每日備份、不寫週／月封存也不清理過期檔，以免部署帳號寫不進或刪不掉 root 擁有的備份而中止），核對發布標籤，再交給
`scripts/deploy_web_bluegreen.sh`：

1. 建置新版 image（靜態檔在建置時整理），舊版照常服務。
2. `check_migration_compat` 檢查待套用 migration；相容就先套用（`lock_timeout` 10 秒），舊版仍在服務。
3. 在閒置的那色（`web-blue`／`web-green`）啟動新版，healthcheck 通過才繼續；起不來就停在這裡，流量不動。
4. 把 `/srv/dmis-data/dmis-next/proxy/active.conf` 改成新色並 `nginx -s reload`：手上的請求由舊 worker 處理完，新請求進新版。
5. 等 15 秒排空後**停止但保留**舊的那色（仍是上一版 image，供秒退），再更新管理指令容器與背景工作。
6. 照舊驗證 HTTP/2 connector、正式網域、`record_release` 與部署標記。

- `tunnel-proxy` 只在 compose 設定改變時重建；重建時先起同 alias 的暫代 nginx（`dmis-next-proxy-bridge`）接手，不出現 502。設定檔改了只需 reload（掛整個 `deployment/nginx` 目錄）。
- WebSocket 共編在切換時會斷一次，瀏覽器 1 秒後自動重連到新版。
- 有不相容 migration（刪除／改名欄位等，規則見 [開發驗證](DEVELOPMENT.md)）時自動改用短暫停機部署：先停舊版再遷移，使用者看到約 15～20 秒「系統更新中」頁（與改版前的中斷時間相當；nginx 在連不到 Django 時回 503 並自動重新整理），log 會標明。
- `--rollback` 用 `docker start` 啟動上一色、就緒後切回並停止目前那色；只切 web 流量，管理容器與背景工作仍是新版，資料庫不倒退，所以只適用於相容 migration 的版本，之後應盡快發修正版（部署標記改成上一版，下次部署會重新套用 main）。
- 從單一 web 改成藍綠已在 1.86.47（2026-10-21）完成：舊 web 換成管理指令容器、tunnel-proxy 以暫代代理重建並綁 19999。腳本本身有更新時，合併後會自動改用新版繼續。
- 查目前顏色：`./scripts/deploy_web_bluegreen.sh active`；兩色與暫代代理都只在本專案的 compose network 內。

資料庫與 Redis 不會因應用更新而重啟。任一檢查失敗時不得用 `docker compose down`
繞過保護，應依 log 修正或回復前一個已驗證版本。

### 資料庫連線數

- **連線池（T-477）**：web-blue／web-green 用 Django 內建 PostgreSQL 連線池，設定在 `docker-compose.django.prod.yml` 的 `x-web-color`：最少 2 條、最多 10 條，借不到連線時最多等 10 秒，借出前先做健康檢查。
  - worker、管理指令容器（`web`）、排程指令都不開連線池，`CONN_MAX_AGE` 是 0。
  - daphne 是 ASGI，每個請求換一條執行緒，所以不能用 `CONN_MAX_AGE`：連線不會被重用，還會越積越多。用連線池時 `CONN_MAX_AGE` 必須維持 0。
  - 管理指令與排程指令是一次性程序，跑完就關連線。
- **worker 連線（T-484）**：RQ worker 用 `sales.rq_worker.DjangoSimpleWorker`，每個 job 前後各呼叫一次 `close_old_connections()`，所以每個 job 都用新連線，閒置時不佔連線。
  - 原本的 `rq.worker.SimpleWorker` 在同一個程序裡跑 job，Django 只在 request 前後關連線，第一個 job 開的連線會一直留著。資料庫重啟後，之後每個 job 都會失敗，直到 worker 重啟。
  - 只開 `CONN_HEALTH_CHECKS` 沒有用：沒有呼叫 `close_old_connections()` 就不會重做健康檢查。
- **worker 排程（T-496）**：三個 worker 的指令都帶 `--with-scheduler`（`docker-compose.django.yml`）。`Retry(interval=...)` 的重試、`enqueue_in`／`enqueue_at` 的 job 都先進排程區（ScheduledJobRegistry），由 scheduler 到時間搬回佇列；沒開就永遠不會執行。
  - scheduler 是 worker 另外 fork 的子程序，只讀寫 Redis，不開資料庫連線。
  - 每個佇列一把 Redis 鎖（`rq:scheduler-lock:<佇列>`），同一佇列同時只有一個 scheduler 在搬；多個 worker 都帶這個參數也不會重複搬。
  - 確認有啟動：worker log 會有 `Scheduler for <佇列> started with PID ...`。
  - 上線後，之前卡在排程區、時間已過的 job 會被立刻搬回佇列補跑一次。
- **交易閒置逾時（T-484）**：web、三個 worker 都設 `DJANGO_DB_IDLE_IN_TRANSACTION_TIMEOUT: "60"`（`docker-compose.django.yml`）。交易中兩個查詢之間閒置超過 60 秒，PostgreSQL 就關掉那條連線，避免忘了結束的交易一直佔住連線和鎖。
  - 只計算交易中的閒置空檔，不限制交易總長度，也不中斷正在執行的查詢；持續下查詢的長匯入、匯出不受影響。
  - 這個值用連線參數 `options` 帶給 PostgreSQL。設了 `options` 後 libpq 會忽略 `PGOPTIONS`，所以 settings 會把 `PGOPTIONS` 併在前面；部署跑 migration 時的 `lock_timeout` 靠它生效。
  - 被關掉時，該請求或 job 會失敗，PostgreSQL log 會出現 `terminating connection due to idle-in-transaction timeout`。先找出交易裡做了什麼耗時的事（呼叫外部服務、產生大檔），把它移到交易外面。
  - pg_dump 連線時會自己把這個值設成 0，備份不受影響。不在 Django 裡的連線（手動 psql）不套用。
  - 設成 `"0"` 或拿掉這個變數就不設定。
- **上限算法**：應用連線 ≤ 2 色 × 10（部署重疊、排空約 30 秒內）＋ 3 個 worker（各 1 條）＋ 管理指令與排程（約 3）＋ 部署時 migration 檢查與套用（2）＋ 備份與手動 psql（2），合計約 30 條。PostgreSQL `max_connections` 是 100，扣掉保留的 3 條，應用可用 97 條。平常只有接流量那色在跑，閒置時約常駐 2 條。
  - 調大 `DJANGO_DB_POOL_MAX_SIZE` 前先照上式重算。
- **查看連線**（唯讀）：

  ```bash
  docker compose -f docker-compose.django.yml -f docker-compose.django.prod.yml exec -T db sh -c \
    'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "select client_addr, state, count(*) from pg_stat_activity where backend_type = '"'"'client backend'"'"' group by 1, 2"'
  ```

- **連線池滿了**：請求最多等 10 秒，之後回 500，daphne log 會出現 `PoolTimeout`。
  - 先查是不是有請求長時間占用連線，例如大檔下載、大型報表。
  - 要關掉連線池：從 `x-web-color` 拿掉 `DJANGO_DB_POOL_*` 再部署；如果是剛啟用連線池的那一版，也可以先用 `--rollback` 回到沒有連線池的上一版。

### 簽署存檔 PDF（T-514）

- 訂購單、個資同意書在客人按「確認簽署」時，由 web 在同一個交易內用 reportlab 產生含簽名的 PDF，寫回原附件欄位（一份約 0.1 秒），不跑 Chromium、不排背景佇列。失敗整筆不存，簽署頁請客人重簽；daphne log 關鍵字 `簽署存檔 PDF 產生失敗`。
- 字型：reportlab 讀 T-508 的文件字型 TTF（映像 `/usr/local/share/fonts/dmis-doc`，CI `~/.local/share/fonts/dmis-doc`，其他環境用環境變數 `DMIS_DOC_FONT_DIR` 指定 `tools/document_fonts/build.py ttf` 的輸出）。找不到時退回文泉驛／AR PL，PDF 照樣產生，只是字形和網頁不同；部署後簽一張測試單，唯讀看 PDF 內嵌的字型名稱是 `DMISDocSans`／`DMISDocKai`。
- 列印一律回 PDF（已簽讀存檔、未簽產生空白、退稅同意書接在同一份）；只有 2.62.x 留下、PDF 還沒產生的舊單才會走快照列印頁。
- 部署 T-514 前：在舊版先跑 `render_signed_documents --sweep`、`--retry`、`--verify`，唯讀確認 `SignedDocumentRender` 沒有 pending／running／failed（完整性報告的數字是 0）。
- 退版（`deploy_django.sh --rollback` 回 2.62.1）：T-514 簽的單已有 PDF、方式是電子簽署，舊版直接印 PDF，資料相容；沒有 migration。

### 2.62.x 舊單的簽署快照（T-506；T-516 收掉背景轉檔）

- 2.62.0–2.62.1 簽署時 web 只凍結 HTML 快照（`media/orders/signing-snapshots/`，永久保留，部署前備份涵蓋 media）與 SHA-256（`SignedDocumentRender`）。T-514 起新簽的單不再建立快照。
- T-516（使用者 2026-12-10 選 A）移除背景轉檔：`documents` 佇列、`render_signed_documents --sweep／--retry`、補排／重試 timer 的 unit 檔與安裝腳本、`html_pdf.py`、正式映像的 Playwright／Chromium 都拿掉；ocr-worker 只聽 `ocr`。
  - 正式主機從來沒有安裝過這兩個 timer，部署時不需要停用或刪除任何 systemd unit。
  - 部署前 PM 唯讀查過：`SignedDocumentRender`、只有快照的舊單、快照事件、快照檔、`documents` 佇列都是 0。
- 只有快照、沒有存檔 PDF 的舊單（`signed_pdf.print_source`＝snapshot）照舊能看（`order_signed_snapshot`）、能印（快照列印頁，瀏覽器端組合，不需要 Chromium）、能刪除簽署；檔案總覽、打包下載、NAS 列快照原件（.html）。訂單頁標示「只有簽署快照（無存檔 PDF）」。
- 核對：`docker compose -f docker-compose.django.yml -f docker-compose.django.prod.yml exec -T web python manage.py render_signed_documents --verify` 只讀重算每份快照的 SHA-256，不符或讀不到時 exit code 1。daphne log 關鍵字：`簽署快照 SHA-256 與紀錄不符`。
- 先擴充後收斂：0242 只從程式狀態移除背景轉檔用的 7 個欄位（資料庫替 `pdf_title`／`pdf_author` 補 `db_default=""`，不寫資料），下一版的 0243 才刪資料庫欄位。
- 退版：
  - T-516 第一版 → 2.62.2：`--rollback` 安全，資料庫欄位都還在，2.62.2 的 web 不會把工作排進 `documents` 佇列。`--rollback` 只切換 web，worker 和管理指令容器仍是新版，所以回切後沒有背景轉檔；在 0 筆的前提下沒有影響。
  - 刪除欄位的第二版之後：只能退回第一版；要回 2.62.2 得先 `migrate sales 0242` 再重新部署那個標籤，否則完整性報告會 500。

## 各版退版注意

- T-96 統一撥款對帳（2026-10-22）：
  - 回到上一版：部署上一版，反向 migration 0196 只刪除未入帳、金額 0 的平台撥款列。14760B 重算後的預計撥款 28,800 保留，不還原。
  - 已入帳的平台單：如果平台撥款已在對帳頁入帳過才 rollback，舊版不認得平台撥款列（`system_key=platform_disbursement`）。之後該訂單只要再同步一次收款，收支的「實際車價收入」就會還原成入帳前的人工值。
  - 做法：rollback 前先唯讀列出已入帳的平台撥款列，回舊版後逐張到收支人工重填；否則不要 rollback，改以修正版往前修。

## 儲存、備份與排程

正式 PostgreSQL 保留於 SSD，媒體與本機備份位於 `/srv/dmis-data/dmis-next`。
`dmis-next-backup.timer` 每日執行：

- PostgreSQL 每日備份保留 14 天、每週 8 週、每月約 12 個月；過期清理只由此排程執行。
- 媒體每日同步目前鏡像，另建立每週與每月封存。
- 每週與每月封存每期只建立一次；已存在（例如凌晨 root 排程已建立）就保留原檔，部署當天再跑備份不會因覆寫被拒而中止。
- 部署前備份（`deploy_django.sh`）只做每日備份與媒體鏡像（`DMIS_BACKUP_DAILY_ONLY=1`），週／月封存只由此排程（root）建立；週日或每月 1 號凌晨排程跑完前部署也不會因封存資料夾屬 root 而中止。
- 備份成功後寫 `restore-drills/backup-latest.json`（只有完成時間，0644；web 容器已唯讀掛載該目錄）；寫不進去只記 WARNING，不影響備份與部署。superuser 首頁在它超過 36 小時、找不到，或還原演練失敗／逾期時顯示「備份需要檢查」（T-398）。部署前備份在 `git merge` 前執行、用的是舊腳本，所以首次上線後要到下一次排程備份才會產生此檔。

```bash
findmnt /srv/dmis-data
systemctl status dmis-next-backup.timer
journalctl -u dmis-next-backup.service -n 100 --no-pager
```

只有備份檔存在不代表可還原；重大 migration 或儲存異動前應在隔離環境演練還原。
舊的 `dmis-next_django_media` volume 是遷移回復點，確認新儲存與還原流程前不得刪除。

### 異地備份到 Ubuntu 備份主機（T-406，尚未安裝）

- `dmis-next-offsite-backup.timer` 每小時 15 分執行 `scripts/offsite_backup.sh`：用 `backup_django_data.sh`（只做每日、不清理）在 `offsite-staging/` 產生 dump 與媒體鏡像，連同設定包（`.env`、`.env.django`、`secrets/`、`deployed-sha`；主機另有的設定用 systemd drop-in 加進 `DMIS_OFFSITE_CONFIG_PATHS`）以 restic 加密送到另一地點的專用備份主機（Ubuntu Server 24.04）上的 rest-server（`--append-only --private-repos`，只綁 Tailscale 位址）。設定包從原位置備份、保留權限，另附權限清單；log 與狀態檔不出現設定包路徑或內容。不動本機每日備份資料夾與 `backup-latest.json`。
- secret 只放 root 專用檔 `/etc/dmis-next/offsite/{repository,password}`（0600），以 `--repository-file`／`--password-file` 傳給 restic；腳本會檢查擁有者與權限，輸出遮掉網址帳密。主機金鑰在主機上；使用者的救援密碼不存主機。設定步驟 `scripts/offsite_backup_setup.sh`：`connect`、`recovery-key`、`verify-recovery`、`export-config`、`restore-latest`、`adopt` 由使用者用自己的終端機 `ssh -t` 執行、自己輸入密碼（從 /dev/tty 讀、不回顯）；`init` 由 PM 執行。
- 備份主機：`deployment/offsite/backup-host/setup_backup_host.sh` 安裝。Docker 要等 LUKS 加密碟（TPM 自動解鎖）掛在 `/srv/dmis-backup`、Tailscale 位址出現才啟動；自動更新需要重開機時固定 04:40；SSH 只允許金鑰、不允許 root；ufw 只開 SSH 給指定網段。兩個容器：`backup-host-rest-server.compose.yml`、`backup-host-maintenance.compose.yml`。
- 正式主機只新增快照、不 forget／prune。過期清理由備份主機的維護容器（`nas_maintenance.sh`，不接網路、直接讀本機倉庫、用備份主機專用維護金鑰）每月 1 日 03:30 執行 forget --prune（每小時 48／每日 14／每週 8／每月 12）與 check --read-data-subset=5%，結果另存「維護紀錄快照」；每小時備份讀這份紀錄寫進狀態檔。換主機後的舊主機金鑰也在這個容器 `revoke-key` 作廢。
- `dmis-next-offsite-restore-drill.timer` 每月 1 日 06:30 執行 `scripts/offsite_restore_drill.py`：取回最新快照（超過 3 小時算失敗），核對設定包權限與備份當下相同，沿用 `restore_drill.py` 的隔離還原與 Django 檢查。
- 結果寫 `restore-drills/offsite-backup-latest.json`、`offsite-drill-latest.json`；superuser 首頁在異地備份失敗、超過 2 小時沒成功、備份主機自動清理失敗／找不到／超過 40 天，或異地演練失敗／超過 40 天時提示。檔案不存在（尚未安裝）不提示。
- 安裝：`sudo scripts/install_django_offsite_backup_timer.sh`（先確認 restic 已裝、secret 檔已建立）。

### 工作日行事曆

`dmis-next-calendar-sync.timer` 每月 1 日同步當年與次年的政府辦公日曆。下載、網域、
重新導向、檔案大小或內容驗證失敗時保留既有資料；人工例外日期不會被覆蓋。

```bash
sudo bash scripts/install_django_calendar_sync_timer.sh
systemctl list-timers dmis-next-calendar-sync.timer --all
sudo systemctl start dmis-next-calendar-sync.service
journalctl -u dmis-next-calendar-sync.service -n 50 --no-pager
```

### 每月價格表分發

`dmis-next-price-list-distribution.timer` 每日防呆：缺少本月清單時補建，並於每月最後
一天預先建立隔月清單。

```bash
sudo bash scripts/install_django_price_list_distribution_timer.sh
systemctl list-timers dmis-next-price-list-distribution.timer --all
python manage.py generate_price_list_distribution --month 2026-09
```

### 每日台數獎金同步

`dmis-next-volume-bonus-sync.timer` 每日清晨依規則重算全部車行台數獎金的試算，補上漏掉的即時重算。
2.18.0 起（T-203）不再自動入帳：要在車行傭金與獎勵〈給付〉頁籤按「結算」才加進傭金支出；已結算的組不重算。可重複執行。

```bash
sudo bash scripts/install_django_volume_bonus_timer.sh
systemctl list-timers dmis-next-volume-bonus-sync.timer --all
python manage.py sync_volume_bonus
```

### 每週原廠官網檢查

`dmis-next-official-catalog-check.timer` 每週一清晨檢查 SYM、SUZUKI 官網，只寫入比對紀錄；有新車款、變動或讀取失敗時通知 admin。

```bash
sudo bash scripts/install_django_official_catalog_timer.sh
systemctl list-timers dmis-next-official-catalog-check.timer --all
journalctl -u dmis-next-official-catalog-check.service -n 50 --no-pager
```

### 訂單檔案同步到 NAS

系統內的檔案仍是正本；`search-worker` 處理 `archive` 佇列，把每張訂單的檔案複製到
`/mnt/od/DMIS訂單/<車型>/<年>/<月>/<車行>_<車主>_<車型>_<訂單編號>/`（2026-10-13 使用者選定）。
訂單或其檔案一有異動就排入同步；車主、車型、日期改了資料夾跟著搬。NAS 斷線不影響訂單操作，
錯誤記在 `OrderArchiveRecord.last_error`，恢復後由下次異動或每日補同步補上。

- `.env`：`DJANGO_ORDER_ARCHIVE_PATH=/mnt/od`（主機路徑，掛進 search-worker 的 `/app/order-archive`）。
- `.env.django`：`DMIS_ORDER_ARCHIVE_DIR=/app/order-archive`（留空即停用）。
- 首次啟用或要全部重做：`docker compose ... exec -T search-worker python manage.py sync_order_archive [訂單編號…]`；加 `--verify` 只核對 NAS 與系統是否一致。
- 每日 03:40 補同步（需 sudo 安裝一次）：

```bash
sudo bash scripts/install_django_order_archive_timer.sh
systemctl list-timers dmis-next-order-archive-sync.timer --all
```

### 證件辨識暫存清理

`dmis-next-id-ocr-purge.timer` 每天 02:10（排在 02:30 備份之前）在 `web` 容器跑 `purge_id_ocr_jobs`，
清掉過期的證件辨識暫存照片、辨識結果與資料列；保存期限與範圍見 BUSINESS_RULES〈證件裁切與草稿範圍〉。
已進每週／每月備份封存的照片照封存期限到期。
刪檔失敗時指令結束碼非 0（`journalctl` 看得到），路徑保留、隔天再試。

部署含 T-498 的版本後，依序（在專案目錄）：

1. 先只計算、不變更，核對數字：

   ```bash
   docker compose -f docker-compose.django.yml -f docker-compose.django.prod.yml \
     exec -T web python manage.py purge_id_ocr_jobs --dry-run
   ```

2. 數字合理就正式跑一次：

   ```bash
   docker compose -f docker-compose.django.yml -f docker-compose.django.prod.yml \
     exec -T web python manage.py purge_id_ocr_jobs
   ```

3. 安裝每日排程（sudo 一次）並確認：

   ```bash
   sudo bash scripts/install_django_id_ocr_purge_timer.sh
   systemctl list-timers dmis-next-id-ocr-purge.timer --all
   journalctl -u dmis-next-id-ocr-purge.service -n 50 --no-pager
   ```

回切：先 `sudo systemctl disable --now dmis-next-id-ocr-purge.timer`，再用部署腳本 `--rollback`（沒有 migration）。
先回切程式而 timer 沒關，排程每天會因找不到指令而失敗，但不會造成損害。已刪的照片與資料列不還原。


## 正式備份自動還原演練

詳見 [還原演練與舊系統退役](../RESTORE_DRILL.md)。每週日清晨使用正式備份在隔離
環境還原，逐表核對筆數、附件 SHA-256、Django migration 與健康檢查。結果只供
superuser 在「系統完整性報告」查看；過期、失敗與未執行不會顯示成通過。

```bash
python3 scripts/restore_drill.py
```

此演練不覆寫正式庫，也不代表已完成異地整機切換。舊 Odoo JSON 主檔匯入指令已於 T-405 9-11
移除；未來報表須重新規劃，不沿用已刪除的 Metabase 資料源。

## 清除全部業務資料

2026-10-05 已依使用者要求清除一次，清除前備份在 `/srv/dmis-data/dmis-next/backups/pre-reset-20261005/`。

只在使用者明確要求重新開始時執行，且必須先完成可還原的 DB＋媒體備份
（`scripts/backup_django_data.sh`）。指令預設只預覽各表筆數：

```bash
docker compose -f docker-compose.django.yml -f docker-compose.django.prod.yml \
  exec -T web python manage.py reset_business_data
```

加上 `--confirm 清除全部業務資料` 才會在單一交易內清除訂單、庫存、匯入、主檔與規則，
並刪除這些資料引用的附件檔。保留帳號與權限、門市、馭盛公司資料（訂購單公司資訊）、
通路類別、工作日與假日、報表定義與版本歷程；帳號的預設店別會清空，須重新選擇。重建順序見使用者手冊「首次建立基本資料」。
