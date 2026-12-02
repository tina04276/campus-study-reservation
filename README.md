# 校園自習空間預約系統

使用 FastAPI、PostgreSQL 16 和原生 HTML、CSS、JavaScript。學生可查看開放時間與座位圖、預約一般座位、VIP 或研究室、管理點數錢包、取消及報到／離場。管理者可建立學生、維護空間及配置，並查閱預約和付款紀錄。

新資料庫會初始化 A–E 示範區的 56 個可預約單位，初始容量 66 人。總數由資料庫即時計算。所有時段以 Asia/Taipei 顯示。初始化會保留資料庫內的既有使用者與歷史交易。

## 部署到 Render

1. 將本專案放到 GitHub 儲存庫分支的根目錄。在 Render 選 **New → Blueprint**，連接儲存庫，選擇有本專案的分支。Blueprint Path 使用根目錄的 `render.yaml`。
2. Blueprint 會在 Singapore 區域建立新的免費 Web Service 和免費 PostgreSQL，透過 Render 內部連線連接。免費 PostgreSQL 自建立起 30 天到期，每個 Render workspace 最多同時一個。請在按 **Deploy Blueprint** 前確認兩項資源皆顯示 Free。免費 Web Service 閒置 15 分鐘會休眠，首次開啟可能等約一分鐘。
3. 在 Render 設定自己的 `ADMIN_EMAIL` 和初始 `ADMIN_PASSWORD`，密碼至少 8 字元且最多 72 個 UTF-8 位元組。Render 自動產生 `JWT_SECRET` 與老師帳號的 `TEACHER_DEMO_PASSWORD`。
4. 此 Blueprint 明確啟用課堂用的模擬儲值 `PAYMENT_MODE=demo`，不扣取真實款項。若改為其他值或刪除此變數，建立及確認儲值回傳 HTTP 503。
5. Render 顯示服務已就緒後開啟服務的 HTTPS 網址。以老師帳號確認能登入，並確認老師只能操作自己的預約與錢包。

API 文件位於 `/docs`，健康檢查位於 `/api/health`。初始管理者只在該 Email 尚未存在時建立。已建立的帳號不會因重新部署而重設密碼。


## 老師登入

- 網址使用 Render Web Service 的 `https://…onrender.com` 網址，首頁直接顯示 Email 與密碼欄。
- 老師的試用 Email 固定為 `teacher-demo@campus.example.com`，權限與學生相同，初始點數為零。密碼從 Render **Environment** 的 `TEACHER_DEMO_PASSWORD` 取得，請透過私人管道提供給老師。
- 沿用既有 Web Service 時，先備份 PostgreSQL，再保留 `DATABASE_URL` 及 `JWT_SECRET`，於 **Environment** 新增自己的 `ADMIN_EMAIL`、`ADMIN_PASSWORD` 與隨機的 `TEACHER_DEMO_PASSWORD`。老師密碼必須為 20–72 個 UTF-8 位元組；可用 `python -c "import secrets; print(secrets.token_urlsafe(32))"` 產生。更新或移除此變數後重新部署，即會撤銷舊老師登入與工作階段。資料庫保留老師原有預約。
- 應用程式以 bcrypt 儲存密碼雜湊，限制重複登入嘗試，並在 Render 回應啟用 HTTPS 安全標頭。初次升級會使舊版公開示範的預設密碼失效，既有資料及自訂密碼仍會保留。

## 在本機啟動

需要 Python 3.12、Docker Compose 和 PostgreSQL 16。Compose 提供本機 PostgreSQL，只綁定 IPv4 loopback。也可以改用既有的 PostgreSQL 16 並提供其連線字串。

```sh
docker compose up -d postgres
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export DATABASE_URL='postgresql://campus:local-campus-db@127.0.0.1:55432/campus'
export JWT_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export ADMIN_EMAIL='admin@example.com'
read -rs ADMIN_PASSWORD
export ADMIN_PASSWORD
export PAYMENT_MODE=demo
uvicorn main:app --port 3000
```

在 `read -rs ADMIN_PASSWORD` 後輸入自行設定的密碼並按 Enter。開啟 `http://127.0.0.1:3000` 即可登入。本機重新啟動仍要使用同一個 JWT 密鑰，才能讓已簽發的登入權杖延續至到期。

## 舊資料升級

先備份並在備份副本試跑。應用程式在 PostgreSQL advisory transaction lock 內進行結構更新、分類與設備正規化、舊座位配置及一致性檢查。驗證失敗會回滾。初始資料與結構更新有版本記錄。

空白資料庫會建立完整 A–E 示範配置。系統會比對原 GitHub 專案的 V2 示範配置，完全吻合的區位才會補上新座位並更新場地配置；原座位 ID、座標、營業時間及預約均保留。若有另一組正式維護的基準，可在啟動前提供 `LEGACY_V2_BASELINE` JSON。

JSON 的最外層鍵為 A、B、C、D。各區值包含 `name`、`category`、`location`、`hourly_rate`、`capacity`、`equipment`、`is_active`、`grid_rows`、`grid_cols`、`aisle_col`、`entrance_col` 和 `seats`。設備以名稱排序，座位以 `seat_code` 排序，每筆包含 `seat_code`、`row_no`、`col_no`、`is_active`。請以 V2 **原始示範資料**建立基準；正式庫曾由管理者調整的設定應保留。此擴充以版本記錄限制執行一次。

## 驗收

[驗收結果](docs/VALIDATION.md)列出實際執行的檢查。API 驗收與舊庫升級驗收各使用獨立的空白 PostgreSQL 測試資料庫。

```sh
pip install httpx
# DATABASE_URL 指向空白的 API 測試資料庫，並已設定管理者及 JWT 環境變數
PYTHONPATH=. python tests/acceptance.py
# 使用另一個空白的測試資料庫
PYTHONPATH=. python tests/migration.py
```
