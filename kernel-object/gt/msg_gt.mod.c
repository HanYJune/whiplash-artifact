#include <linux/module.h>
#include <linux/export-internal.h>
#include <linux/compiler.h>

MODULE_INFO(name, KBUILD_MODNAME);

__visible struct module __this_module
__section(".gnu.linkonce.this_module") = {
	.name = KBUILD_MODNAME,
	.init = init_module,
#ifdef CONFIG_MODULE_UNLOAD
	.exit = cleanup_module,
#endif
	.arch = MODULE_ARCH_INIT,
};



static const struct modversion_info ____versions[]
__used __section("__versions") = {
	{ 0xdc50aae2, "__ref_stack_chk_guard" },
	{ 0x8b9200fd, "lookup_address" },
	{ 0xf0fdf6cb, "__stack_chk_fail" },
	{ 0x2f0d7baa, "unregister_kretprobe" },
	{ 0x34bf7831, "param_ops_ulong" },
	{ 0x5e5041e8, "param_ops_int" },
	{ 0xbdfb6dbb, "__fentry__" },
	{ 0x5b8239ca, "__x86_return_thunk" },
	{ 0x2e9eda18, "register_kretprobe" },
	{ 0x122c3a7e, "_printk" },
	{ 0x83a7c051, "module_layout" },
};

static const u32 ____version_ext_crcs[]
__used __section("__version_ext_crcs") = {
	0xdc50aae2,
	0x8b9200fd,
	0xf0fdf6cb,
	0x2f0d7baa,
	0x34bf7831,
	0x5e5041e8,
	0xbdfb6dbb,
	0x5b8239ca,
	0x2e9eda18,
	0x122c3a7e,
	0x83a7c051,
};
static const char ____version_ext_names[]
__used __section("__version_ext_names") =
	"__ref_stack_chk_guard\0"
	"lookup_address\0"
	"__stack_chk_fail\0"
	"unregister_kretprobe\0"
	"param_ops_ulong\0"
	"param_ops_int\0"
	"__fentry__\0"
	"__x86_return_thunk\0"
	"register_kretprobe\0"
	"_printk\0"
	"module_layout\0"
;

MODULE_INFO(depends, "");


MODULE_INFO(srcversion, "69F627E59B72A0120C30C9C");
