// Keep one upstream TSK image/filesystem handle alive across directory requests.
#include "tsk/libtsk.h"

#include <clocale>
#include <cstdio>
#include <cstdint>
#include <fcntl.h>
#include <io.h>
#include <limits>
#include <memory>
#include <string>

namespace {
constexpr size_t kMaxRequestBytes = 1024 * 1024;

template <typename Character>
bool decimal(const std::basic_string<Character>& text, uint64_t& result) {
    if (text.empty()) return false;
    result = 0;
    for (Character character : text) {
        if (character < '0' || character > '9') return false;
        const unsigned int digit = static_cast<unsigned int>(character - '0');
        if (result > (std::numeric_limits<uint64_t>::max() - digit) / 10) return false;
        result = result * 10 + digit;
    }
    return true;
}

bool prefix_to_wide(const std::string& prefix, std::wstring& wide) {
    if (prefix.empty() || prefix.front() != '/' || prefix.back() != '/') return false;
    if (prefix.find_first_of(std::string("\0\t\r\n:\\", 6)) != std::string::npos) return false;
    size_t start = 1;
    while (start < prefix.size()) {
        const size_t end = prefix.find('/', start);
        const std::string segment = prefix.substr(start, end - start);
        if (segment == "." || segment == "..") return false;
        start = end + 1;
    }
    const int size = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, prefix.data(),
                                       static_cast<int>(prefix.size()), nullptr, 0);
    if (!size) return false;
    wide.resize(size);
    return MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, prefix.data(),
                              static_cast<int>(prefix.size()), &wide[0], size) == size;
}

// EOF is only accepted between complete newline-terminated requests.
int read_request(std::string& request) {
    request.clear();
    for (;;) {
        const int character = std::getc(stdin);
        if (character == EOF) return std::ferror(stdin) || !request.empty() ? -1 : 0;
        if (character == '\n') return 1;
        if (character == 0 || character == '\r' || request.size() >= kMaxRequestBytes) return -1;
        request.push_back(static_cast<char>(character));
    }
}

bool finish_response(unsigned int result) {
    if (std::fflush(stdout) || std::fflush(stderr)) return false;
    // TSK uses fwprintf on Windows: binary mode during TSK output emits UTF-16
    // NUL bytes. Preserve fls's text-mode code page; only frame bytes are binary.
    if (_setmode(_fileno(stdout), _O_BINARY) == -1 ||
        _setmode(_fileno(stderr), _O_BINARY) == -1) return false;
    const std::string status = std::string(1, '\0') + std::to_string(result) + "\n";
    const std::string end("\0END\n", 5);
    // Do not mix narrow stdio with TSK's already wide-oriented FILE streams.
    auto write_frame = [](int descriptor, const std::string& frame) {
        size_t written = 0;
        while (written < frame.size()) {
            const int count = _write(descriptor, frame.data() + written,
                                     static_cast<unsigned int>(frame.size() - written));
            if (count <= 0) return false;
            written += count;
        }
        return true;
    };
    if (!write_frame(_fileno(stdout), status) || !write_frame(_fileno(stderr), end)) return false;
    return std::fflush(stdout) == 0 && std::fflush(stderr) == 0 &&
           _setmode(_fileno(stdout), _O_TEXT) != -1 &&
           _setmode(_fileno(stderr), _O_TEXT) != -1;
}
}  // namespace

int wmain(int argc, wchar_t** argv) {
    if (_setmode(_fileno(stdin), _O_BINARY) == -1 ||
        _setmode(_fileno(stdout), _O_TEXT) == -1 ||
        _setmode(_fileno(stderr), _O_TEXT) == -1) return 2;
    std::setlocale(LC_ALL, "");  // Match fls, including the current Windows code page.
    if (argc == 2 && std::wstring(argv[1]) == L"--version") {
        return std::printf("The Sleuth Kit ver %s\n", tsk_version_get_str()) < 0 ? 2 : 0;
    }
    uint64_t sector_size = 0, offset = 0;
    if (argc != 4 || !decimal(std::wstring(argv[2]), sector_size) ||
        !sector_size || sector_size > std::numeric_limits<unsigned int>::max() ||
        !decimal(std::wstring(argv[3]), offset) ||
        offset > static_cast<uint64_t>(std::numeric_limits<TSK_OFF_T>::max()) / sector_size) {
        std::fputs("Expected image, positive sector size, and nonnegative sector offset.\n", stderr);
        return 2;
    }
    const TSK_TCHAR* images[] = {argv[1]};
    std::unique_ptr<TSK_IMG_INFO, decltype(&tsk_img_close)> image(
        tsk_img_open(1, images, TSK_IMG_TYPE_RAW, static_cast<unsigned int>(sector_size)), tsk_img_close);
    if (!image) { tsk_error_print(stderr); return 1; }
    std::unique_ptr<TSK_FS_INFO, decltype(&tsk_fs_close)> fs(
        tsk_fs_open_img(image.get(), static_cast<TSK_OFF_T>(offset * sector_size), TSK_FS_TYPE_FAT32),
        tsk_fs_close);
    if (!fs) { tsk_error_print(stderr); return 1; }

    std::string request;
    for (;;) {
        const int state = read_request(request);
        if (!state) return 0;
        if (state < 0) { std::fputs("Invalid or incomplete request.\n", stderr); return 2; }
        TSK_INUM_T inode = fs->root_inum;
        int walk_flags = TSK_FS_DIR_WALK_FLAG_UNALLOC | TSK_FS_DIR_WALK_FLAG_RECURSE;
        std::wstring prefix = L"/";
        if (request != "ROOT\t/") {
            const size_t split = request.find('\t', 4);
            uint64_t parsed_inode = 0;
            if (request.compare(0, 4, "DIR\t") || split == std::string::npos ||
                !decimal(request.substr(4, split - 4), parsed_inode) ||
                !prefix_to_wide(request.substr(split + 1), prefix)) {
                std::fputs("Invalid directory request.\n", stderr);
                return 2;
            }
            inode = parsed_inode;
            walk_flags = TSK_FS_DIR_WALK_FLAG_ALLOC | TSK_FS_DIR_WALK_FLAG_UNALLOC;
        }
        tsk_error_reset();
        const uint8_t result = tsk_fs_fls(fs.get(), static_cast<TSK_FS_FLS_FLAG_ENUM>(
            TSK_FS_FLS_FILE | TSK_FS_FLS_DIR | TSK_FS_FLS_MAC | TSK_FS_FLS_FULL), inode,
            static_cast<TSK_FS_DIR_WALK_FLAG_ENUM>(walk_flags), &prefix[0], 0);
        if (result) tsk_error_print(stderr);
        if (!finish_response(result)) return 3;
    }
}
