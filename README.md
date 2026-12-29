# Batch Overlay Tool

Ứng dụng Windows 64 bit để ghép video theo thư mục hoặc dựng video từ ảnh, tiếng nguồn, hiệu ứng và phụ đề. Bản v5.28 tự chuyển lối tắt của các phiên bản cũ trên cùng máy khi mở bản mới.

**[Tải bản Windows mới nhất](https://github.com/hieu2705/batch-overlay-tool/releases/latest/download/BatchOverlayTool-Windows-x64.zip)** · [Xem các phiên bản](https://github.com/hieu2705/batch-overlay-tool/releases) · [Hướng dẫn chi tiết](HUONG_DAN.txt)

## Bắt đầu

Tải `BatchOverlayTool-Windows-x64.zip`, giải nén toàn bộ vào một thư mục có quyền ghi rồi chạy `BatchOverlayTool.exe`. Bản Windows đã kèm Python và FFmpeg. Chọn chế độ ở đầu cửa sổ.

**Khi thoát bình thường**, tool đặt lại cả hai chế độ về mặc định và làm trống cả hai hàng đợi. Chuyển tab hoặc khởi động lại để cài cập nhật vẫn giữ phiên. Hãy dùng **Lưu bộ mới** hoặc **Lưu dự án…** trước khi thoát nếu muốn làm tiếp. Các tệp đã lưu riêng, video đã xuất và tệp nguồn vẫn còn nguyên.

Tool giữ một bản sao gần nhất cho mỗi tệp làm việc đã thay đổi trong thư mục `Phien-truoc` cạnh ứng dụng. Có thể dùng **Mở dự án…** để mở `Lam-anh.story.json`. Bản sao có thể được thay thế vào lần thoát sau.

### Lối tắt trên máy người dùng

Giải nén vào thư mục cố định trên máy rồi mở `BatchOverlayTool.exe` của bản mới một lần. Tool kiểm tra các bản cài trong `%LOCALAPPDATA%\Programs` và các lối tắt trên Desktop, trong menu Start của tài khoản Windows hiện tại. Những lối tắt trỏ tới bản cũ nhận diện được sẽ chuyển sang bản đang mở, kể cả khi lối tắt đã đổi tên. Việc này hoạt động khi mất mạng.

Vào **Cập nhật phần mềm** để xem kết quả hoặc bấm **Quét lại lối tắt**. Thư mục cài cũ vẫn được giữ. Các lối tắt ban đầu được sao lưu trong `%LOCALAPPDATA%\BatchOverlayTool\shortcut-backups`. Tool bỏ qua Startup, bản bằng hoặc mới hơn, bản không nhận diện được và lối tắt dự phòng `previous-version.lnk`. Các biểu tượng ghim trên thanh tác vụ và lối tắt dùng chung của máy nằm ngoài phạm vi quét.

## 1 · Làm oppa video

1. Thêm thư mục video nguồn, chọn video nền và thiết lập nơi xuất. Có thể lưu thông số riêng cho từng thư mục.
2. Nhấp đúp vào cột **Cắt đầu (s)** hoặc **Cắt cuối (s)** để sửa số giây. Dùng Ctrl để chọn từng dòng hoặc Shift để chọn một dải. Nếu vừa nhập số giây cho cả nhóm, bấm **Áp dụng cho N thư mục đã chọn**.
3. Bấm **RENDER N THƯ MỤC ĐÃ CHỌN** để chạy riêng nhóm hoặc **RENDER HÀNG ĐỢI** để xuất tất cả.

## 2 · Làm ảnh

Trong **Âm thanh & xuất**, chọn **Tự động (ưu tiên GPU)** hoặc **NVIDIA NVENC**. Tool có thể dùng GPU để xoay ảnh và dùng lại các khung hình của chu kỳ chuyển động trước khi ghép các lớp khác và phụ đề. Dự án mới mặc định 1280×720. Dự án đã lưu giữ nguyên độ phân giải.

**Xuất đồng thời** cho phép xuất tối đa 3 video khi cả nhóm dùng NVENC và máy đủ CPU, RAM. Chọn **Tối đa 2 video** hoặc **Từng video** nếu đang chạy ứng dụng khác. Tốc độ hiển thị là tổng tốc độ của các video đang xuất. Bản thử 10 giây luôn chạy riêng.

1. Trong **Nguồn**, chọn video, ảnh và phụ đề nếu có. Mặc định ảnh phủ khung hình, video cung cấp tiếng và thời lượng. Bật lớp **Hình video nguồn** nếu muốn thấy hình của video.
2. Chọn hoặc dán đường dẫn thư mục video, ảnh và phụ đề. Khi đủ ba thư mục, tool tự ghép theo số đầu tên và hiện hình đầu tiên sẵn sàng. Ví dụ `001 - Tập 6.mp4`, `1.jpg` và `001 - Tập 6.pt.srt` tạo thành một dòng. Nếu phụ đề nằm cùng video, chọn cùng thư mục cho cả hai ô. Dùng **Quét lại** khi thêm tệp vào thư mục hoặc khi không dùng phụ đề. Nếu đang chỉnh dự án khác, bạn có thể lưu hoặc hủy trước khi thay danh sách.
   - Ở hàng **Effects**, chọn chuyển động có sẵn hoặc bấm **Chọn .prfpset…**. Nút **Nhập Effects (.prfpset)…** trên thanh công cụ cũng áp dụng cho ảnh nền và mở phần chỉnh chuyển động. **Áp dụng cho mọi ảnh** chỉ sao chép chuyển động, tốc độ, độ lắc và mức zoom.
   - Ở hàng **MP4 / PNG**, bấm **Chọn file…** để phủ video hoặc ảnh lên khung hình. Có thể chọn **Thư mục FX** rồi chọn file trong danh sách bên dưới. Video hiệu ứng tự lặp và tắt tiếng.
   - Khi bật **Xóa phông xanh**, tool tự khử viền xanh trên lớp hiệu ứng có màu cần xóa là `#00FF00`, giúp tuyết giữ màu trắng. Bỏ chọn nếu tệp đã có nền trong suốt. Bấm **Chỉnh…** ở hàng **MP4 / PNG** để chỉnh ngưỡng và độ mềm viền.
   - **Áp dụng lớp phủ cho tất cả** chỉ sao chép lớp phủ. **Bỏ** gỡ lớp phủ ở dòng hiện tại.
3. Trong **Lớp & hiệu ứng**, chọn lớp rồi kéo trên hình để di chuyển, lăn chuột để đổi cỡ. Hai lớp **Góc trên phải** và **Góc dưới trái** cần ảnh hoặc video hiệu ứng của bạn. Có thể dùng PNG trong suốt hoặc xóa phông trong **Màu và phông**.
4. Trong **Phụ đề**, nhấp đúp từng câu để sửa chữ và thời gian. Kéo và lăn chuột trên hình để chỉnh vị trí và cỡ chữ. Tool lấy nội dung và thời gian từ SRT, VTT hoặc ASS rồi áp dụng kiểu chữ bạn chọn. **Xuất SRT…** giữ mốc trong bảng, không cộng độ dịch dùng cho video.
5. Trong **Âm thanh & xuất**, chọn mức cắt, âm lượng và độ phân giải. Chọn thư mục xuất khác thư mục video nguồn. Xem nhanh trong tool không có tiếng. **Thử 10s có tiếng** tạo và mở MP4 dài tối đa 10 giây từ mốc hiện tại trong thư mục con `Xem thu`.
6. **Áp dụng bố cục cho tất cả** sao chép lớp, chuyển động, kiểu và độ dịch phụ đề, mức cắt, âm lượng và cài đặt xuất. Mỗi dòng giữ riêng video, ảnh nền và nội dung phụ đề. Dùng Ctrl hoặc Shift rồi bấm **Xuất đã chọn**, hoặc bấm **XUẤT TẤT CẢ**.

Trong **Chuyển động**, chọn mẫu có sẵn hoặc **Nhập .prfpset…** cho lớp đang chỉnh. Tool hỗ trợ Premiere Motion với Scale và Rotation cố định hoặc có mốc tuyến tính. Cần bật Uniform Scale, giữ Position và Anchor Point ở giữa. Các hiệu ứng khác và plugin Premiere chưa được hỗ trợ.

**Lưu dự án…** tạo tệp `.story.json` chứa thiết lập, đường dẫn và phụ đề. Giữ tệp nguồn tại chỗ để **Mở dự án…** và chỉnh tiếp. Kiểm tra đường dẫn và nội dung phụ đề trước khi chia sẻ dự án.

### Phụ đề cho nhiều video

Trong **Phụ đề → Kiểu chữ và vị trí**, chọn phông khác nếu muốn. Dự án cũ giữ phông đã lưu. **Tối đa 2 dòng** mặc định bật. Khi xem trước và xuất video, tool cân lại những dòng quá dài, sau đó giảm cỡ chữ riêng cho câu vẫn chưa vừa. Tệp SRT và nội dung trong bảng giữ nguyên. Bỏ chọn để dùng cách xuống dòng cũ.

Bấm **Áp dụng phụ đề cho tất cả** để sao chép trạng thái hiển thị, giới hạn dòng, phông, màu, viền, nền, vị trí và độ dịch cho bộ đang mở. Mỗi video giữ lời thoại và mốc thời gian riêng. Tích thêm **Cả các bộ trong hàng đợi** nếu muốn cập nhật cả các bộ đã xếp.

### Render lần lượt các bộ thư mục

1. Chỉnh một dòng mẫu rồi mở **Hàng đợi → + Thêm nhiều bộ…**. Chọn thư mục cha chứa các bộ như `T18`, `T19`, `T20`. Chọn nhiều bộ bằng Ctrl hoặc Shift. Mỗi bộ dùng bố cục, hiệu ứng và thiết lập xuất của dòng mẫu, tự ghép tệp theo số và lưu riêng vào `clip` trong bộ đó.
2. Mỗi bộ cần hai thư mục `nguon` và `anh` (có thể dùng tên có dấu). Nếu bật **Ghép phụ đề**, tool tìm phụ đề trong `sub`, `srt` hoặc `phụ đề`. Nếu không có thư mục riêng, tool tìm trong `nguon`. Khi bổ sung ảnh hoặc phụ đề sau, chọn bộ rồi bấm **Ghép lại tệp thiếu**.
3. Muốn giữ các chỉnh sửa riêng cho từng video, dùng **Nguồn → + Xếp hàng bộ này**. Bạn có thể nhấp đúp một bộ để sửa, rồi xếp lại và xác nhận thay bộ đó. Thao tác này đặt lại tiến độ của bộ. Dùng **Đổi…** để chọn nơi lưu riêng cho từng bộ.
4. Sắp xếp bằng **Lên** và **Xuống**, sau đó bấm **RENDER HÀNG ĐỢI** hoặc **Render đã chọn**. Tool chờ cả bộ hoàn tất mới chạy bộ tiếp theo. Trong cùng một bộ, có thể xuất song song với NVENC hoặc chọn **Từng video**.

Nhấp đúp ô **Hiệu ứng** để chọn file MP4 hoặc PNG riêng cho một bộ. Để nhiều bộ dùng cùng file, giữ Ctrl hoặc Shift khi chọn rồi bấm **Chọn file…** bên phải. Các video đã có lớp phủ sẽ giữ thiết lập xóa phông, vị trí và độ mờ của mình.

Sau khi **Dừng**, bấm render để tiếp tục trong cùng phiên. Mặc định tool bỏ qua video đã xuất xong từ hàng đợi này nếu tệp vẫn còn tại nơi lưu. Khi đổi tệp hiệu ứng hoặc kiểu phụ đề trong hàng đợi, các dòng có thay đổi sẽ được xuất lại ở lần chạy tiếp theo. Tệp trùng tên được giữ nguyên, video mới có thêm số ở cuối tên.

### Dùng chung hiệu ứng phông xanh

Khi nhiều dòng dùng ảnh nền JPEG (`.jpg`, `.jpeg`) và cùng một video hiệu ứng, bật **Xóa phông xanh** rồi bấm **Áp dụng lớp phủ cho tất cả** nếu muốn dùng cùng thiết lập. Khi xuất bằng NVIDIA NVENC, tool tự dùng lại lớp phủ đã tách phông cho các dòng tương thích. Bản tạm giữ nguyên chất lượng hình ảnh và độ trong suốt của lớp phủ.

Tool lưu bản tạm trong thư mục xuất và tự dọn khi đợt xuất kết thúc. Một video hiệu ứng dài **5 phút ở 1280×720, 30 hình/giây** có thể cần thêm khoảng **4,5 GB** ngoài dung lượng các video thành phẩm. Mức thực tế tùy tệp hiệu ứng. Nếu không đủ chỗ cho bản tạm hoặc thiết lập không tương thích, tool xử lý hiệu ứng riêng cho từng video.

## Cập nhật phần mềm

Từ v5.17, mỗi lần mở tool sẽ có một lần kiểm tra GitHub chạy ngầm. Chỉ khi có bản mới đã xác minh, tool mới hiện thông báo kèm dung lượng và ghi chú thay đổi.

- **Cập nhật ngay** sẽ tải, kiểm tra, cài và mở lại tool. Có thể bấm **Hủy** trong lúc chờ. Nếu tool vẫn đang render khi tải xong, hãy bấm **Cài cập nhật** sau khi render kết thúc.
- **Để sau** sẽ đóng thông báo cho lần mở này. Bạn vẫn có thể bấm **Cập nhật phần mềm** trên thanh trên để kiểm tra lại. Nếu mất mạng, tool vẫn mở và render bình thường.

Người đang dùng v5.16 bấm **Cập nhật phần mềm** → **Tải cập nhật** → **Cài cập nhật** để nâng cấp lần đầu.

Tool kiểm tra chữ ký Ed25519 của thông tin phát hành và SHA-256 của tệp ZIP. Bản mới được giải nén ở thư mục riêng trong `%LOCALAPPDATA%\Programs`, tự kiểm tra khởi động rồi nhận bản sao hàng đợi, cấu hình và bộ thông số. Dùng lối tắt Desktop để mở bản mới. Có thể mở lại EXE cũ khi cần. Nếu dùng bản trước v5.16, bạn cần tải thủ công lần đầu.

Khi chia sẻ phần mềm, hãy gửi [trang tải](https://github.com/hieu2705/batch-overlay-tool/releases/latest). Thư mục đã chạy có thể chứa dự án tự lưu và thiết lập cá nhân. Khi kiểm tra cập nhật, tool đọc tệp thông tin phiên bản từ GitHub và gửi phiên bản hiện tại trong tiêu đề HTTP. Video, ảnh, phụ đề, dự án, hàng đợi và cấu hình vẫn ở trên máy.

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
