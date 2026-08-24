// msg_gt.c — ground-truth(정답) 오라클 for the msg_msg leak PoCs.
//
// [역할] leak 도구가 누출한 주소가 맞는지 "채점"하기 위한 정답 제공기.
//        공격 일부가 아님(공격자는 못 씀) — 검증 전용. root + 이 모듈 필요.
//
// [원리] msgsnd()가 호출하는 load_msg()(=msg_msg를 kmalloc하는 커널 함수)에
//        kretprobe를 걸어, 반환값(=새 msg_msg의 커널 VA)을 가로챔. 그 값이 바로
//        user-space leak이 알아맞히려는 주소.
//
// [유저 인터페이스] /sys/module/msg_gt/parameters/last_addr
//        가장 최근에 할당된(payload==target_len) msg_msg의 커널 VA를 노출.
//        leak 도구가 victim을 msgsnd한 직후 이 파일을 읽어 정답(K0)을 stash →
//        맨 끝에 leak 결과와 대조. (dmesg 로그도 처음 max_log개까지 찍음.)
//
// Build:  make    Load:  sudo insmod msg_gt.ko [target_len=96]
// last_addr 읽기:  cat /sys/module/msg_gt/parameters/last_addr

#include <linux/module.h>
#include <linux/kernel.h>
#include <linux/kprobes.h>
#include <linux/ptrace.h>
#include <linux/err.h>
#include <linux/atomic.h>
#include <linux/mm.h>
#include <asm/pgtable.h>           // lookup_address(), PG_LEVEL_*

static int target_len = 96;          // only log msg_msgs of this payload size
module_param(target_len, int, 0644);
MODULE_PARM_DESC(target_len, "payload size to log (0 = log all)");

static int max_log = 2;              // stop after N logs (startup A,B = first 2)
module_param(max_log, int, 0644);
MODULE_PARM_DESC(max_log, "log only the first N matching allocations (0 = all)");

// most-recent matching msg_msg kernel VA, readable from userspace at
// /sys/module/msg_gt/parameters/last_addr — lets a tool learn K in-run.
static unsigned long last_addr;
module_param(last_addr, ulong, 0444);
MODULE_PARM_DESC(last_addr, "kernel VA of the most recent matching msg_msg");

// direct-map mapping size of last_addr in bytes (4096 / 2MiB / 1GiB, 0=not mapped).
// PoC needs the object on a 2MB-mapped page for the page-size-mispredict signal;
// a 4KB-split page gives no signal → lets us classify P1_NONE failures.
static unsigned long last_pagesize;
module_param(last_pagesize, ulong, 0444);
MODULE_PARM_DESC(last_pagesize, "page-table mapping size (bytes) of last_addr");

static atomic_t counter = ATOMIC_INIT(0);

struct lm_data { size_t len; };

// Leaf mapping size (bytes) of a kernel VA, via the exported lookup_address().
static unsigned long mapping_size(unsigned long addr)
{
    unsigned int level;
    pte_t *pte = lookup_address(addr, &level);

    if (!pte)
        return 0;
    switch (level) {
    case PG_LEVEL_1G: return 1UL << 30;  // 1 GiB
    case PG_LEVEL_2M: return 1UL << 21;  // 2 MiB
    case PG_LEVEL_4K: return 1UL << 12;  // 4 KiB
    default:          return 0;
    }
}

// entry: stash the 2nd arg (len) — x86-64 SysV ABI puts it in %rsi
static int lm_entry(struct kretprobe_instance *ri, struct pt_regs *regs)
{
    struct lm_data *d = (struct lm_data *)ri->data;
    d->len = (size_t)regs->si;
    return 0;
}

// return: the msg_msg pointer comes back in %rax (regs_return_value)
static int lm_ret(struct kretprobe_instance *ri, struct pt_regs *regs)
{
    struct lm_data *d = (struct lm_data *)ri->data;
    unsigned long p = regs_return_value(regs);
    int n;

    if (!p || IS_ERR((void *)p))
        return 0;
    if (target_len && d->len != (size_t)target_len)
        return 0;

    last_addr = p;                   // always expose the latest to sysfs
    last_pagesize = mapping_size(p);

    n = atomic_inc_return(&counter);
    if (max_log && n > max_log)      // don't flood the log past A,B
        return 0;
    pr_info("msg_gt: #%d len=%zu  msg_msg=0x%016lx  "
            "VA[31:21]=0x%03lx  VA[30:21]=0x%03lx (idx=%lu)\n",
            n, d->len, p,
            (p >> 21) & 0x7FF,
            (p >> 21) & 0x3FF,
            (p >> 21) & 0x3FF);
    return 0;
}

static struct kretprobe krp = {
    .handler       = lm_ret,
    .entry_handler = lm_entry,
    .data_size     = sizeof(struct lm_data),
    .maxactive     = 64,
    .kp.symbol_name = "load_msg",
};

static int __init mg_init(void)
{
    int ret = register_kretprobe(&krp);
    if (ret < 0) {
        pr_err("msg_gt: register_kretprobe(load_msg) failed: %d\n", ret);
        return ret;
    }
    pr_info("msg_gt: hooked load_msg (target_len=%d). "
            "Run the tool, then `dmesg | grep msg_gt`; #1=A, #2=B.\n",
            target_len);
    return 0;
}

static void __exit mg_exit(void)
{
    unregister_kretprobe(&krp);
    pr_info("msg_gt: unloaded (missed=%d, total logged=%d)\n",
            krp.nmissed, atomic_read(&counter));
}

module_init(mg_init);
module_exit(mg_exit);
MODULE_LICENSE("GPL");
MODULE_AUTHOR("way-prediction");
MODULE_DESCRIPTION("ground truth: log msg_msg kernel VA via kretprobe on load_msg");
