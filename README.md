# Batch Overlay Tool

Ứng dụng Windows 64 bit để ghép nền và hiệu ứng, cắt đầu và cuối video, rồi xuất hàng loạt theo thư mục.

**[Tải bản Windows mới nhất](https://github.com/hieu2705/batch-overlay-tool/releases/latest/download/BatchOverlayTool-Windows-x64.zip)** · [Xem các phiên bản](https://github.com/hieu2705/batch-overlay-tool/releases) · [Hướng dẫn chi tiết](HUONG_DAN.txt)

## Bắt đầu

1. Tải `BatchOverlayTool-Windows-x64.zip`, giải nén toàn bộ vào một thư mục có quyền ghi rồi chạy `BatchOverlayTool.exe`. Bản Windows đã kèm Python và FFmpeg.
2. Thêm thư mục video nguồn, chọn video nền và thiết lập nơi xuất. Có thể lưu thông số riêng cho từng thư mục.
3. Nhấp đúp vào cột **Cắt đầu** hoặc **Cắt cuối** để sửa số giây. Dùng Ctrl để chọn từng dòng hoặc Shift để chọn một dải. Nếu vừa nhập số giây cho cả nhóm, bấm **Áp dụng cho N thư mục đã chọn**.
4. Bấm **RENDER N THƯ MỤC ĐÃ CHỌN** để chạy riêng nhóm hoặc **RENDER HÀNG ĐỢI** để xuất tất cả.

## Cập nhật phần mềm

Từ v5.17, mỗi lần mở tool sẽ có một lần kiểm tra GitHub chạy ngầm. Chỉ khi có bản mới đã xác minh, tool mới hiện thông báo kèm dung lượng và ghi chú thay đổi.

- **Cập nhật ngay** sẽ tải, kiểm tra, cài và mở lại tool. Có thể bấm **Hủy** trong lúc chờ. Nếu tool vẫn đang render khi tải xong, hãy bấm **Cài cập nhật** sau khi render kết thúc.
- **Để sau** sẽ đóng thông báo cho lần mở này. Bạn vẫn có thể bấm **Cập nhật phần mềm** trên thanh trên để kiểm tra lại. Nếu mất mạng, tool vẫn mở và render bình thường.

Người đang dùng v5.16 bấm **Cập nhật phần mềm** → **Tải cập nhật** → **Cài cập nhật** để nâng cấp lần đầu.

Tool kiểm tra chữ ký Ed25519 của thông tin phát hành và SHA-256 của tệp ZIP. Bản mới được giải nén ở thư mục riêng trong `%LOCALAPPDATA%\Programs`, tự kiểm tra khởi động rồi nhận bản sao hàng đợi, cấu hình và bộ thông số. Dùng lối tắt Desktop để mở bản mới. Có thể mở lại EXE cũ khi cần. Nếu dùng bản trước v5.16, bạn cần tải thủ công lần đầu.

Khi chia sẻ, hãy gửi [trang tải](https://github.com/hieu2705/batch-overlay-tool/releases/latest). Thư mục đã chạy có thể chứa đường dẫn video và thiết lập cá nhân. Khi kiểm tra, tool đọc tệp thông tin phiên bản từ GitHub và gửi phiên bản hiện tại trong tiêu đề HTTP. Video, hàng đợi và cấu hình vẫn ở trên máy.

## Chạy mã nguồn

Dùng Windows 10/11 x64 và Python 3.12 có Tk. Đặt `ffmpeg.exe`, `ffprobe.exe` trong `ffmpeg/bin` hoặc PATH. Bản bổ sung hỗ trợ lọc GPU có tên `ffmpeg-gpu.exe`.

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -v
python batch_overlay_tool.py
```

## Đóng gói và phát hành

Trên máy phát hành, cập nhật `CURRENT_VERSION` trong `updater.py`. Thư mục `support` trong ví dụ chứa `ffmpeg/bin` và `licenses` lấy từ bản tin cậy. Chỉ dùng các chương trình đã kiểm tra nguồn gốc vì bước chuẩn bị chạy chúng để lấy phiên bản và giấy phép.

```powershell
python -m PyInstaller --noconfirm --windowed --onedir --name BatchOverlayTool batch_overlay_tool.py
python prepare_bundle.py dist/BatchOverlayTool support
Copy-Item HUONG_DAN.txt dist/BatchOverlayTool
python make_release.py --folder dist/BatchOverlayTool --notes "Ghi chú thay đổi của phiên bản"
```

Tạo GitHub Release công khai có tag `v` kèm đúng phiên bản, ví dụ `v5.16`. Đính kèm cả `BatchOverlayTool-Windows-x64.zip` và `update.json` từ thư mục `release/v5.16`. Đặt làm bản ổn định mới nhất. Giữ nguyên tên hai tệp.

Khóa ký riêng được Windows DPAPI bảo vệ trong hồ sơ người phát hành. Cần sử dụng đúng tài khoản và máy đã tạo khóa để phát hành cập nhật tương thích. Không đưa khóa lên GitHub. Với một kho phát hành độc lập, chạy `python make_release.py --init-key` trên máy của bạn, đổi `PUBLIC_KEY_HEX` và `REPOSITORY` trong `updater.py` trước khi build lần đầu. Bản đã phát hành sẽ không tự tin cậy một khóa khác.

## Thành phần đi kèm

FFmpeg và FFprobe chạy thành tiến trình riêng. Các tệp trong `licenses` của bản Windows liệt kê phiên bản, tùy chọn biên dịch và giấy phép cho từng tệp thực thi. Bản v5.16 dùng FFmpeg 7.1 essentials, FFmpeg 7.1.1 full cho GPU và FFprobe 9.0.2 full từ [Gyan](https://www.gyan.dev/ffmpeg/builds/). Xem [các bản dựng](https://github.com/GyanD/codexffmpeg/releases), [kho mã nguồn FFmpeg](https://ffmpeg.org/releases/) và các thông báo đi kèm trong ZIP.
