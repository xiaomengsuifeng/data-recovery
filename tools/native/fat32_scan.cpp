// Keep one upstream TSK image/filesystem handle alive across directory requests.
#include "tsk/libtsk.h"

#include <clocale>
#include <algorithm>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <exception>
#include <fcntl.h>
#include <io.h>
#include <limits>
#include <memory>
#include <string>
#include <vector>

namespace {
constexpr size_t kMaxRequestBytes = 1024 * 1024;

// TSK 4.15's uncached, non-sector-sized read can report a full length after
// a failed/zero lower-level read. Always request whole aligned sectors and
// expose bytes to the caller only after the complete request is validated.
ssize_t read_exact(TSK_IMG_INFO* image, uint64_t offset, char* buffer, size_t length) {
    const uint64_t sector = image->sector_size;
    if (!sector || image->size < 0 || offset > static_cast<uint64_t>(image->size) ||
        length > static_cast<uint64_t>(image->size) - offset) return -1;
    if (!length) return 0;
    const uint64_t aligned = offset - offset % sector;
    const uint64_t span = ((offset % sector + length + sector - 1) / sector) * sector;
    if (span > static_cast<uint64_t>(image->size) - aligned ||
        span > static_cast<uint64_t>(std::numeric_limits<ssize_t>::max())) return -1;
    std::vector<char> block(static_cast<size_t>(span), 0);
    tsk_error_reset();
    const ssize_t got = tsk_img_read(image, static_cast<TSK_OFF_T>(aligned), block.data(), block.size());
    if (got != static_cast<ssize_t>(block.size()) || tsk_error_get_errno()) return -1;
    std::memcpy(buffer, block.data() + (offset - aligned), length);
    return static_cast<ssize_t>(length);
}

uint16_t le16(const unsigned char* p) {
    return static_cast<uint16_t>(p[0] | (p[1] << 8));
}

uint32_t le32(const unsigned char* p) {
    return static_cast<uint32_t>(le16(p)) | (static_cast<uint32_t>(le16(p + 2)) << 16);
}

struct Geometry {
    uint64_t origin, fat_start, fat_bytes, data_start, end;
    uint32_t cluster_bytes, clusters, root;
    unsigned int copies, active;
    bool mirrored;
    unsigned int sector_bytes = 0, boot_sector = 0;
};

bool parse_geometry(const unsigned char* boot, uint64_t origin, unsigned int sector, Geometry& g) {
    const uint32_t sectors = le32(boot + 32), fat_sectors = le32(boot + 36);
    const unsigned int reserved = le16(boot + 14), copies = boot[16], per_cluster = boot[13];
    const unsigned int flags = le16(boot + 40), active = flags & 0x80 ? flags & 15 : 0;
    const uint64_t heap = reserved + static_cast<uint64_t>(copies) * fat_sectors;
    if ((sector != 512 && sector != 1024 && sector != 2048 && sector != 4096) ||
        le16(boot + 11) != sector || boot[510] != 0x55 || boot[511] != 0xaa ||
        !(boot[0] == 0xe9 || (boot[0] == 0xeb && boot[2] == 0x90)) ||
        !per_cluster || per_cluster > 128 || (per_cluster & (per_cluster - 1)) ||
        !reserved || (copies != 1 && copies != 2) || !fat_sectors ||
        le16(boot + 17) || le16(boot + 19) || le16(boot + 22) || le16(boot + 42) ||
        (flags & ~0x008f) || active >= copies || sectors <= heap ||
        (boot[21] != 0xf0 && boot[21] < 0xf8) ||
        (le16(boot + 48) != 0 && le16(boot + 48) != 0xffff && le16(boot + 48) >= reserved) ||
        (le16(boot + 50) != 0 && le16(boot + 50) != 0xffff && le16(boot + 50) >= reserved))
        return false;
    const uint64_t count = (sectors - heap) / per_cluster;
    const uint32_t root = le32(boot + 44);
    if (count < 65525 || count > 0x0fffffee || root < 2 || root >= count + 2 ||
        static_cast<uint64_t>(fat_sectors) * sector < (count + 2) * 4)
        return false;
    g = {origin, origin + static_cast<uint64_t>(reserved) * sector,
         static_cast<uint64_t>(fat_sectors) * sector, origin + heap * sector,
         origin + static_cast<uint64_t>(sectors) * sector,
         sector * per_cluster, static_cast<uint32_t>(count), root,
         copies, active, !(flags & 0x80), sector, 0};
    return true;
}

bool geometry(TSK_IMG_INFO* raw, uint64_t origin, unsigned int sector, Geometry& g) {
    if ((sector != 512 && sector != 1024 && sector != 2048 && sector != 4096) ||
        raw->size < 0 || origin > static_cast<uint64_t>(raw->size) ||
        static_cast<uint64_t>(raw->size) - origin < sector) return false;
    std::vector<unsigned char> boot(sector);
    if (read_exact(raw, origin, reinterpret_cast<char*>(boot.data()), sector) != sector) return false;
    if (parse_geometry(boot.data(), origin, sector, g)) return g.end <= static_cast<uint64_t>(raw->size);
    // Never reinterpret a recognized other filesystem or a FAT12/16 root BPB.
    if (!std::memcmp(boot.data() + 3, "NTFS    ", 8) ||
        !std::memcmp(boot.data() + 3, "EXFAT   ", 8) ||
        (le16(boot.data() + 17) && le16(boot.data() + 22))) return false;
    std::vector<unsigned int> locations{6};
    const unsigned int pointer = le16(boot.data() + 50), reserved = le16(boot.data() + 14);
    if (pointer && pointer != 0xffff && pointer < reserved && pointer != 6) locations.push_back(pointer);
    unsigned int found = 0;
    for (unsigned int location : locations) {
        const uint64_t at = origin + static_cast<uint64_t>(location) * sector;
        if (at > static_cast<uint64_t>(raw->size) || static_cast<uint64_t>(raw->size) - at < sector) continue;
        if (read_exact(raw, at, reinterpret_cast<char*>(boot.data()), sector) != sector) return false;
        Geometry candidate{};
        if (!parse_geometry(boot.data(), origin, sector, candidate) ||
            le16(boot.data() + 50) != location || location >= le16(boot.data() + 14) ||
            candidate.end > static_cast<uint64_t>(raw->size)) continue;
        g = candidate;
        g.boot_sector = location;
        ++found;
    }
    return found == 1;
}

// TSK 4.15 always reads FAT0. Redirect only those reads before opening the FS,
// so its root-directory and allocation caches are built from the active copy.
// Both this adapter and the original raw image expose read operations only.
struct ActiveImage {
    TSK_IMG_INFO info;
    TSK_IMG_INFO* raw;
    Geometry geometry;
    bool read_failed;
};

ssize_t active_read(TSK_IMG_INFO* image, TSK_OFF_T off, char* buffer, size_t length) {
    auto* adapter = reinterpret_cast<ActiveImage*>(image);
    const auto& g = adapter->geometry;
    auto fail = [&]() -> ssize_t {
        // The outer TSK reader has the same bug. Mark the whole session as
        // failed and zero its buffer so swallowed errors cannot expose memory.
        adapter->read_failed = true;
        std::memset(buffer, 0, length);
        return -1;
    };
    if (adapter->read_failed || off < 0 || static_cast<uint64_t>(off) > g.end ||
        length > g.end - static_cast<uint64_t>(off)) return fail();
    size_t total = 0;
    while (total < length) {
        const uint64_t position = static_cast<uint64_t>(off) + total;
        uint64_t translated = position, boundary = g.end;
        if (g.boot_sector && position < g.origin) boundary = g.origin;
        else if (g.boot_sector && position < g.origin + g.sector_bytes) {
            boundary = g.origin + g.sector_bytes;
            translated += static_cast<uint64_t>(g.boot_sector) * g.sector_bytes;
        }
        else if (position < g.fat_start) boundary = g.fat_start;
        else if (position < g.fat_start + g.fat_bytes) {
            boundary = g.fat_start + g.fat_bytes;
            translated += g.active * g.fat_bytes;
        }
        const size_t count = static_cast<size_t>(std::min<uint64_t>(length - total, boundary - position));
        const ssize_t got = read_exact(adapter->raw, translated, buffer + total, count);
        if (got != static_cast<ssize_t>(count)) return fail();
        total += got;
        if (static_cast<size_t>(got) != count) break;
    }
    return static_cast<ssize_t>(total);
}

void active_close(TSK_IMG_INFO* image) { delete reinterpret_cast<ActiveImage*>(image); }
void active_stat(TSK_IMG_INFO*, FILE*) {}

bool fat_value(TSK_IMG_INFO* raw, const Geometry& g, uint32_t cluster, uint32_t& value) {
    unsigned char bytes[4];
    const unsigned int first = g.mirrored ? 0 : g.active;
    const unsigned int last = g.mirrored ? g.copies : first + 1;
    for (unsigned int table = first; table < last; ++table) {
        const uint64_t position = g.fat_start + table * g.fat_bytes + static_cast<uint64_t>(cluster) * 4;
        if (read_exact(raw, position, reinterpret_cast<char*>(bytes), 4) != 4)
            return false;
        const uint32_t current = le32(bytes) & 0x0fffffff;
        if (table != first && current != value) return false;
        value = current;
    }
    return true;
}

int extract(TSK_IMG_INFO* raw, TSK_FS_INFO* fs, const Geometry& g, uint64_t inode) {
    // FAT32 inode addresses are 32-byte directory entries, starting at 3 at
    // firstdatasect. Read the source entry directly, not cached candidate data.
    if (inode < 3 || inode - 3 >= (g.end - g.data_start) / 32) {
        std::fputs("Invalid FAT32 file record.\n", stderr); return 1;
    }
    unsigned char entry[32];
    const uint64_t position = g.data_start + (inode - 3) * 32;
    if (read_exact(raw, position, reinterpret_cast<char*>(entry), sizeof entry) != sizeof entry ||
        entry[0] != 0xe5 || (entry[11] & 0xd8) || (entry[11] & 0x0f) == 0x0f) {
        std::fputs("FAT32 record is not a deleted regular file.\n", stderr); return 1;
    }
    const uint32_t size = le32(entry + 28);
    const uint32_t first = (static_cast<uint32_t>(le16(entry + 20)) << 16) | le16(entry + 26);
    if (first & 0xf0000000) { std::fputs("Invalid FAT32 starting cluster.\n", stderr); return 1; }
    if (!size) return 0;
    if (first < 2 || first >= g.clusters + 2) {
        std::fputs("FAT32 starting cluster is outside the source.\n", stderr); return 1;
    }
    uint32_t next = 0;
    if (!fat_value(raw, g, first, next)) {
        std::fputs("FAT32 allocation copies disagree or cannot be read.\n", stderr); return 1;
    }
    if (!next) {
        // With no residual chain, retain the upstream contiguous/free-cluster
        // recovery heuristic and its explicit unverified/partial result rules.
        const int result = tsk_fs_icat(fs, inode, TSK_FS_ATTR_TYPE_DEFAULT, 0, 0, 0,
                                      TSK_FS_FILE_WALK_FLAG_NONE);
        if (result) tsk_error_print(stderr);
        return result;
    }
    // Preflight the entire retained chain before writing any output. A file's
    // directory size is at most 4 GiB; this needs at most 8 Mi entries + 32 MiB
    // of visited bits even on the largest supported FAT32 volume.
    const size_t count = (static_cast<uint64_t>(size) + g.cluster_bytes - 1) / g.cluster_bytes;
    std::vector<uint32_t> chain;
    chain.reserve(count);
    std::vector<unsigned char> seen((static_cast<size_t>(g.clusters) + 7) / 8, 0);
    uint32_t cluster = first;
    for (size_t index = 0; index < count; ++index) {
        if (cluster < 2 || cluster >= g.clusters + 2 ||
            (seen[(cluster - 2) / 8] & (1u << ((cluster - 2) % 8)))) {
            std::fputs("FAT32 retained chain loops or leaves the source.\n", stderr); return 1;
        }
        seen[(cluster - 2) / 8] |= 1u << ((cluster - 2) % 8);
        chain.push_back(cluster);
        if (!fat_value(raw, g, cluster, next)) {
            std::fputs("FAT32 retained chain copies disagree or cannot be read.\n", stderr); return 1;
        }
        if (index + 1 == count) {
            if (next < 0x0ffffff8) {
                std::fputs("FAT32 retained chain does not end at the recorded file size.\n", stderr); return 1;
            }
        } else if (next < 2 || next >= g.clusters + 2 || next >= 0x0ffffff0) {
            std::fputs("FAT32 retained chain is truncated, reserved, or bad.\n", stderr); return 1;
        }
        cluster = next;
    }
    std::vector<char> buffer(g.cluster_bytes);
    uint64_t remaining = size;
    for (uint32_t item : chain) {
        const size_t count_bytes = static_cast<size_t>(std::min<uint64_t>(remaining, buffer.size()));
        const uint64_t at = g.data_start + static_cast<uint64_t>(item - 2) * g.cluster_bytes;
        if (at > g.end || count_bytes > g.end - at ||
            read_exact(raw, at, buffer.data(), count_bytes) != count_bytes) {
            std::fputs("FAT32 retained file data could not be read completely.\n", stderr); return 1;
        }
        size_t written = 0;
        while (written < count_bytes) {
            const int result = _write(_fileno(stdout), buffer.data() + written,
                                      static_cast<unsigned int>(count_bytes - written));
            if (result <= 0) { std::fputs("FAT32 output write failed.\n", stderr); return 1; }
            written += result;
        }
        remaining -= count_bytes;
    }
    return 0;
}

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

int run(int argc, wchar_t** argv) {
    if (_setmode(_fileno(stdin), _O_BINARY) == -1 ||
        _setmode(_fileno(stdout), _O_TEXT) == -1 ||
        _setmode(_fileno(stderr), _O_TEXT) == -1) return 2;
    std::setlocale(LC_ALL, "");  // Match fls, including the current Windows code page.
    if (argc == 2 && std::wstring(argv[1]) == L"--version") {
        return std::printf("The Sleuth Kit ver %s\n", tsk_version_get_str()) < 0 ? 2 : 0;
    }
    if (argc == 2 && std::wstring(argv[1]) == L"--capabilities") {
        return std::puts("fat32-recovery-v3") < 0 ? 2 : 0;
    }
    const bool extraction = argc == 6 && std::wstring(argv[1]) == L"--extract";
    const int base = extraction ? 2 : 1;
    uint64_t sector_size = 0, offset = 0, file_inode = 0;
    if ((!extraction && argc != 4) || !decimal(std::wstring(argv[base + 1]), sector_size) ||
        !sector_size || sector_size > std::numeric_limits<unsigned int>::max() ||
        !decimal(std::wstring(argv[base + 2]), offset) ||
        offset > static_cast<uint64_t>(std::numeric_limits<TSK_OFF_T>::max()) / sector_size ||
        (extraction && !decimal(std::wstring(argv[5]), file_inode))) {
        std::fputs("Expected image, positive sector size, and nonnegative sector offset.\n", stderr);
        return 2;
    }
    const TSK_TCHAR* images[] = {argv[base]};
    std::unique_ptr<TSK_IMG_INFO, decltype(&tsk_img_close)> raw(
        tsk_img_open(1, images, TSK_IMG_TYPE_RAW, static_cast<unsigned int>(sector_size)), tsk_img_close);
    if (!raw) { tsk_error_print(stderr); return 1; }
    Geometry g{};
    if (!geometry(raw.get(), offset * sector_size, static_cast<unsigned int>(sector_size), g)) {
        std::fputs("Invalid or truncated FAT32 source geometry.\n", stderr); return 1;
    }
    auto adapter = std::make_unique<ActiveImage>();
    adapter->raw = raw.get();
    adapter->geometry = g;
    std::unique_ptr<TSK_IMG_INFO, decltype(&tsk_img_close)> image(
        tsk_img_open_external(adapter.get(), static_cast<TSK_OFF_T>(g.end),
                              static_cast<unsigned int>(sector_size),
                              active_read, active_close, active_stat), tsk_img_close);
    if (!image) { tsk_error_print(stderr); return 1; }
    ActiveImage* active = adapter.release();  // tsk_img_close owns the external image.
    std::unique_ptr<TSK_FS_INFO, decltype(&tsk_fs_close)> fs(
        tsk_fs_open_img(image.get(), static_cast<TSK_OFF_T>(offset * sector_size), TSK_FS_TYPE_FAT32),
        tsk_fs_close);
    if (!fs || active->read_failed) {
        tsk_error_print(stderr);
        if (active->read_failed) std::fputs("FAT32 source read failed while opening the filesystem.\n", stderr);
        return 1;
    }
    if (extraction) {
        if (_setmode(_fileno(stdout), _O_BINARY) == -1) return 2;
        const int result = extract(raw.get(), fs.get(), g, file_inode);
        if (active->read_failed) {
            std::fputs("FAT32 source read failed during extraction.\n", stderr); return 1;
        }
        return result;
    }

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
        uint8_t result = tsk_fs_fls(fs.get(), static_cast<TSK_FS_FLS_FLAG_ENUM>(
            TSK_FS_FLS_FILE | TSK_FS_FLS_DIR | TSK_FS_FLS_MAC | TSK_FS_FLS_FULL), inode,
            static_cast<TSK_FS_DIR_WALK_FLAG_ENUM>(walk_flags), &prefix[0], 0);
        if (result) tsk_error_print(stderr);
        if (active->read_failed) {
            std::fputs("FAT32 source read failed during directory listing.\n", stderr);
            result = 1;
        }
        if (!finish_response(result)) return 3;
    }
}

int wmain(int argc, wchar_t** argv) {
    try { return run(argc, argv); }
    catch (const std::exception& error) {
        std::fprintf(stderr, "FAT32 helper failed: %s\n", error.what()); return 1;
    }
}
