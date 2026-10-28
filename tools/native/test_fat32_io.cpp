// Test-only executable: include the exact production implementation and inject
// failures below its raw image reader. Never linked into fat32-scan.exe.
#include "tsk/libtsk.h"
TSK_IMG_INFO* fault_open(int, const TSK_TCHAR* const[], TSK_IMG_TYPE_ENUM, unsigned int);
TSK_FS_INFO* fault_fs(TSK_IMG_INFO*, TSK_OFF_T, TSK_FS_TYPE_ENUM);
uint8_t fault_fls(TSK_FS_INFO*, TSK_FS_FLS_FLAG_ENUM, TSK_INUM_T,
                  TSK_FS_DIR_WALK_FLAG_ENUM, TSK_TCHAR*, int32_t);
uint8_t fault_icat(TSK_FS_INFO*, TSK_INUM_T, TSK_FS_ATTR_TYPE_ENUM,
                   uint8_t, uint16_t, uint8_t, TSK_FS_FILE_WALK_FLAG_ENUM);
#define tsk_img_open fault_open
#define tsk_fs_open_img fault_fs
#define tsk_fs_fls fault_fls
#define tsk_fs_icat fault_icat
#define wmain product_wmain
#include "fat32_scan.cpp"
#undef tsk_img_open
#undef tsk_fs_open_img
#undef tsk_fs_fls
#undef tsk_fs_icat
#undef wmain

namespace {
struct FaultImage { TSK_IMG_INFO info; TSK_IMG_INFO* raw; };
std::wstring phase, mode;
bool armed = false, listing_once = false;
unsigned int fault_count = 0;
FaultImage* source = nullptr;

ssize_t injected_read(TSK_IMG_INFO* image, TSK_OFF_T offset, char* data, size_t length) {
    if (!armed) return tsk_img_read(reinterpret_cast<FaultImage*>(image)->raw, offset, data, length);
    ++fault_count;
    if (mode == L"error") {
        tsk_error_reset();
        tsk_error_set_errno(TSK_ERR_IMG_READ);
        tsk_error_set_errstr("Injected raw I/O error");
        return -1;
    }
    if (mode == L"eof") return 0;
    if (length) data[0] = '?';
    return length ? 1 : 0;
}
void close_fault(TSK_IMG_INFO* image) {
    auto* wrapper = reinterpret_cast<FaultImage*>(image);
    if (wrapper->raw) tsk_img_close(wrapper->raw);
    delete wrapper;
}
void clear_cache(TSK_IMG_INFO* image) {
    std::memset(image->cache_len, 0, sizeof image->cache_len);
}
void arm(TSK_IMG_INFO* adapter = nullptr) {
    armed = true;
    if (source) clear_cache(&source->info);
    if (adapter) clear_cache(adapter);
}
int selftest() {
    unsigned int cases = 0;
    for (unsigned int sector : {512u, 4096u}) {
        for (const wchar_t* fault : {L"error", L"eof", L"short"}) {
            mode = fault;
            for (unsigned int length : {4u, 32u, 144u, 512u, 4096u, 65537u}) {
                auto* raw = new FaultImage{};
                tsk_img_open_external(raw, 1048576, sector, injected_read, close_fault, active_stat);
                armed = true;
                std::vector<char> bytes(length, 'X');
                if (read_exact(&raw->info, 17, bytes.data(), length) != -1 ||
                    !std::all_of(bytes.begin(), bytes.end(), [](char c) { return c == 'X'; })) return 10;
                auto* adapter = new ActiveImage{};
                adapter->raw = &raw->info;
                adapter->geometry.end = 1048576;
                tsk_img_open_external(adapter, 1048576, sector, active_read, active_close, active_stat);
                tsk_error_reset();
                // This outer call can lie about its return value. The product
                // must keep its independent failure bit for the handle lifetime.
                tsk_img_read(&adapter->info, 17, bytes.data(), length);
                if (!adapter->read_failed) return 11;
                armed = false;
                tsk_error_reset();
                tsk_img_read(&adapter->info, 17, bytes.data(), length);
                if (!adapter->read_failed) return 12;
                tsk_img_close(&adapter->info);
                tsk_img_close(&raw->info);
                ++cases;
            }
        }
    }
    std::printf("aligned_read_and_sticky_failure_cases=%u\n", cases);
    return 0;
}
}

TSK_IMG_INFO* fault_open(int count, const TSK_TCHAR* const images[], TSK_IMG_TYPE_ENUM type, unsigned int sector) {
    TSK_IMG_INFO* original = tsk_img_open(count, images, type, sector);
    if (!original) return nullptr;
    source = new FaultImage{};
    source->raw = original;
    if (phase == L"geometry") armed = true;
    return tsk_img_open_external(source, original->size, sector, injected_read, close_fault, active_stat);
}
TSK_FS_INFO* fault_fs(TSK_IMG_INFO* image, TSK_OFF_T offset, TSK_FS_TYPE_ENUM type) {
    if (phase == L"fs") arm(image);
    TSK_FS_INFO* fs = tsk_fs_open_img(image, offset, type);
    if (phase == L"extract") arm(image);
    return fs;
}
uint8_t fault_fls(TSK_FS_INFO* fs, TSK_FS_FLS_FLAG_ENUM flags, TSK_INUM_T inode,
                  TSK_FS_DIR_WALK_FLAG_ENUM walk, TSK_TCHAR* prefix, int32_t skew) {
    if (phase == L"listing" && !listing_once) { arm(fs->img_info); listing_once = true; }
    const uint8_t result = tsk_fs_fls(fs, flags, inode, walk, prefix, skew);
    if (phase == L"listing") armed = false;
    return result;
}
uint8_t fault_icat(TSK_FS_INFO* fs, TSK_INUM_T inode, TSK_FS_ATTR_TYPE_ENUM type,
                   uint8_t used, uint16_t id, uint8_t id_used, TSK_FS_FILE_WALK_FLAG_ENUM flags) {
    if (phase == L"icat") arm(fs->img_info);
    return tsk_fs_icat(fs, inode, type, used, id, id_used, flags);
}
int wmain(int argc, wchar_t** argv) {
    if (argc == 2 && std::wstring(argv[1]) == L"--selftest") return selftest();
    if (argc < 4) return 2;
    phase = argv[1]; mode = argv[2];
    const int result = product_wmain(argc - 2, argv + 2);
    std::fprintf(stderr, "injected_reads=%u\n", fault_count);
    return fault_count ? result : 90;
}
