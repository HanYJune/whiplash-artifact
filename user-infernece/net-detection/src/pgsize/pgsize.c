// pgsize.c -- report the page-table mapping level (4K/2M/1G) for a kernel VA.
// Uses lookup_address(), the kernel's own page-table walker (EXPORT_SYMBOL_GPL).
// Resolve the symbol VA in userspace (/proc/kallsyms) and pass it as addr=.
//
//   make
//   ADDR=$(sudo awk '$3=="net_hotdata"{print "0x"$1}' /proc/kallsyms)
//   sudo insmod pgsize.ko addr=$ADDR ; dmesg | tail -1 ; sudo rmmod pgsize
//
// The symbol VA (0xffffffff8...) is the kernel-IMAGE mapping the RX softirq
// actually touches -- that's the page size your probe must match, not the
// direct-map alias of the same physical frame.
#include <linux/module.h>
#include <linux/kernel.h>
#include <linux/mm.h>
#include <asm/pgtable.h>

static unsigned long addr;
module_param(addr, ulong, 0444);
MODULE_PARM_DESC(addr, "kernel virtual address to inspect");

static int __init pgsize_init(void)
{
	unsigned int level;
	pte_t *pte;
	const char *sz = "??";

	if (!addr) {
		pr_info("pgsize: pass addr=0x... (a kernel VA)\n");
		return 0;
	}

	pte = lookup_address(addr, &level);
	if (!pte || pte_none(*pte)) {
		pr_info("pgsize: 0x%lx NOT MAPPED (pte=%px)\n", addr, pte);
		return 0;
	}

	switch (level) {
	case PG_LEVEL_4K: sz = "4KB"; break;
	case PG_LEVEL_2M: sz = "2MB"; break;
	case PG_LEVEL_1G: sz = "1GB"; break;
	default:          sz = "?";   break;
	}

	pr_info("pgsize: 0x%lx  level=%u  size=%s  pte=0x%llx  (-> targets.txt PAGE_SIZE=%s)\n",
		addr, level, sz, (unsigned long long)pte_val(*pte), sz);
	return 0;
}

static void __exit pgsize_exit(void) { }

module_init(pgsize_init);
module_exit(pgsize_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Report kernel VA mapping page size via lookup_address()");
