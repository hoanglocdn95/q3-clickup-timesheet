# q3-clickup-timesheet

Tự động lấy **time tracked** từ ClickUp (giới hạn theo **Folder**) và ghi vào **Google Sheet** lúc **08:30 sáng** mỗi ngày (giờ VN).

## 1) Chuẩn bị ClickUp

- `CLICKUP_TOKEN`: Settings → Apps → Personal API Token.
- `CLICKUP_TEAM_ID`: có trong URL (app.clickup.com/**TEAM_ID**/...).
- `CLICKUP_FOLDER_ID`: mở Folder → xem URL dạng `.../v/f/{FOLDER_ID}`.

## 2) Chuẩn bị Google Sheet & Service Account

- Tạo Google Sheet (trống).
- Tạo Google Cloud Project → enable **Sheets API** + **Drive API**.
- Tạo **Service Account** → tạo **Key (JSON)**.
- Share Google Sheet cho **email** của Service Account (Editor).
- Lấy **SHEET_ID** (chuỗi giữa `/d/` và `/edit` trên URL).

## 3) Secrets & Variables (GitHub Actions)

**Secrets** (Settings → Secrets and variables → Actions → New repository secret):

- `CLICKUP_TOKEN`
- `CLICKUP_TEAM_ID`
- `CLICKUP_FOLDER_ID`
- `SHEET_ID`
- `GOOGLE_SERVICE_ACCOUNT_JSON` ← dán **nguyên văn** nội dung JSON (không thêm ký tự)

**Variables** (tuỳ chọn):

- `TIMEZONE` = `Asia/Ho_Chi_Minh` (mặc định)
- `RANGE_MODE` = `yesterday | last_24h | today | this_week` (mặc định `yesterday`)
- `SHEET_TAB` = `TimeReport` (mặc định)
- `APPEND_MODE`= `true|false` (mặc định `false`)

## 4) Chạy thử

- Vào **Actions** → chọn workflow **Daily ClickUp → Google Sheet** → **Run workflow**.
- Sau khi chạy, kiểm tra Google Sheet:
  - Tab chi tiết: `TimeReport` (hoặc tên bạn set)
  - Tab tổng hợp: `TimeReport-Summary`

## 5) Ghi chú

- Nếu dữ liệu lớn, nên để `RANGE_MODE=yesterday` cho nhanh & ổn định.
- Nếu sheet chưa có dữ liệu, tool tự tạo tab và ghi headers.
- Nếu `APPEND_MODE=true`, tool chỉ append **rows** khi tab đã có dữ liệu (tránh trùng headers).

### Lịch chạy

- Mặc định workflow chạy **mỗi tháng, ngày 1 lúc 08:30 sáng (giờ VN)** để tổng hợp **tháng trước** (`RANGE_MODE=last_month`).
- Bạn có thể chạy tay bất cứ lúc nào tại **Actions → Monthly ClickUp → Google Sheet → Run workflow**.
