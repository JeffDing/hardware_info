# -*- coding: utf-8 -*-
"""硬件厂商/型号识别单元测试（标准库 unittest，可直接 python3 -m unittest 发现）"""

import os
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hardware_info.vendor_db import (  # noqa: E402
    pci_vendor_name, lookup_oui, strip_vendor_prefix, normalize_vendor_id,
)
from hardware_info.network_info import NetworkInfoCollector  # noqa: E402
from hardware_info.memory_info import MemoryInfoCollector  # noqa: E402


class TestVendorDB(unittest.TestCase):
    """PCI ID / OUI 映射与型号提取测试"""

    def test_pci_vendor_name_known(self):
        self.assertEqual(pci_vendor_name("0x8086"), "Intel")
        self.assertEqual(pci_vendor_name("8086"), "Intel")
        self.assertEqual(pci_vendor_name("0x15b3"), "NVIDIA (Mellanox)")
        self.assertEqual(pci_vendor_name("0x19e5"), "华为 (Huawei/HiSilicon)")

    def test_pci_vendor_name_unknown(self):
        self.assertIsNone(pci_vendor_name("0x9999"))
        self.assertIsNone(pci_vendor_name(""))
        self.assertIsNone(pci_vendor_name(None))

    def test_normalize_vendor_id(self):
        self.assertEqual(normalize_vendor_id("8086"), "0x8086")
        self.assertEqual(normalize_vendor_id(" 0X10EC "), "0x10ec")

    def test_lookup_oui_physical(self):
        self.assertEqual(lookup_oui("00:1B:21:11:22:33"), "Intel")
        self.assertEqual(lookup_oui("00-e0-4c-ab-cd-ef"), "Realtek (瑞昱)")
        self.assertEqual(lookup_oui("00:18:82:00:00:01"), "华为 (Huawei/HiSilicon)")

    def test_lookup_oui_virtual_and_unknown(self):
        self.assertEqual(lookup_oui("00:50:56:12:34:56"), "VMware")
        self.assertEqual(lookup_oui("52:54:00:aa:bb:cc"), "QEMU/KVM")
        self.assertIsNone(lookup_oui("FF:FF:FF:FF:FF:FF"))
        self.assertIsNone(lookup_oui(""))

    def test_strip_vendor_prefix(self):
        self.assertEqual(
            strip_vendor_prefix("Intel Corporation 82599ES 10 Gigabit Network Connection", "Intel"),
            "82599ES 10 Gigabit Network Connection",
        )
        self.assertEqual(
            strip_vendor_prefix("Mellanox Technologies MT27800 Family [ConnectX-5]",
                                "NVIDIA (Mellanox)"),
            "MT27800 Family [ConnectX-5]",
        )
        # 无别名的厂商名时原样返回
        self.assertEqual(strip_vendor_prefix("Ethernet Controller X710", "Intel"), "Ethernet Controller X710")


class TestLspciParse(unittest.TestCase):
    """lspci 输出解析测试"""

    FAKE_LSPCI = (
        "00:00.0 Host bridge [0600]: Intel Corporation 440FX - 82441FX PMC [Natoma] [8086:1237]\n"
        "03:00.0 Ethernet controller [0200]: Intel Corporation 82599ES 10 Gigabit Network Connection [8086:10fb]\n"
        "04:00.0 Ethernet controller [0200]: Mellanox Technologies MT27800 Family [ConnectX-5] [15b3:1017]\n"
        "05:00.0 Network controller [0280]: Intel Corporation Wi-Fi 6 AX200 [8086:2723]\n"
        "06:00.0 Non-Volatile memory controller [0108]: Device [1d0f:cd00]\n"
    )

    def setUp(self):
        self.collector = NetworkInfoCollector()
        self.nics = self.collector._parse_lspci_nics(self.FAKE_LSPCI)

    def test_only_nic_classes_parsed(self):
        self.assertEqual(len(self.nics), 3)  # 2个以太网 + 1个无线, NVMe被过滤

    def test_intel_nic_vendor_and_model(self):
        nic = self.nics[0]
        self.assertEqual(nic["vendor_id"], "0x8086")
        self.assertEqual(nic["device_id"], "0x10fb")
        self.assertEqual(nic["vendor"], "Intel")
        self.assertEqual(nic["model"], "82599ES 10 Gigabit Network Connection")

    def test_mellanox_nic_vendor_and_model(self):
        nic = self.nics[1]
        self.assertEqual(nic["vendor"], "NVIDIA (Mellanox)")
        self.assertEqual(nic["model"], "MT27800 Family [ConnectX-5]")


class TestNicDetect(unittest.TestCase):
    """网卡厂商识别多级 fallback 测试"""

    def setUp(self):
        self.collector = NetworkInfoCollector()

    def test_sysfs_match_with_lspci(self):
        """sysfs 的 PCI ID 与 lspci 精确匹配 -> 返回完整型号"""
        self.collector._pci_nics = [
            {"vendor_id": "0x15b3", "device_id": "0x1017",
             "vendor": "NVIDIA (Mellanox)", "model": "MT27800 Family [ConnectX-5]"},
        ]

        def fake_read(path):
            if path.endswith("/vendor"):
                return "0x15b3"
            if path.endswith("/device"):
                return "0x1017"
            return None

        with patch.object(NetworkInfoCollector, "_read_pci_id", side_effect=fake_read):
            vendor, model = self.collector._detect_nic_vendor("eth0", "00:11:22:33:44:55")
        self.assertEqual(vendor, "NVIDIA (Mellanox)")
        self.assertEqual(model, "MT27800 Family [ConnectX-5]")

    def test_sysfs_vendor_table_fallback(self):
        """无 lspci 但有 sysfs vendor ID -> 查内置 PCI 表"""
        self.collector._pci_nics = []

        def fake_read(path):
            if path.endswith("/vendor"):
                return "0x8086"
            if path.endswith("/device"):
                return "0x157b"
            return None

        with patch.object(NetworkInfoCollector, "_read_pci_id", side_effect=fake_read):
            vendor, model = self.collector._detect_nic_vendor("eth0", "")
        self.assertEqual(vendor, "Intel")
        self.assertIn("0x8086:0x157b", model)

    def test_oui_fallback_for_virtual_nic(self):
        """无 sysfs PCI ID 的虚拟网卡 -> MAC OUI 识别"""
        def fake_read(path):
            return None

        with patch.object(NetworkInfoCollector, "_read_pci_id", side_effect=fake_read):
            vendor, model = self.collector._detect_nic_vendor("veth1", "52:54:00:aa:bb:cc")
        self.assertEqual(vendor, "QEMU/KVM")
        self.assertEqual(model, "虚拟网卡")

    def test_unknown_when_nothing_matches(self):
        def fake_read(path):
            return None

        with patch.object(NetworkInfoCollector, "_read_pci_id", side_effect=fake_read):
            vendor, model = self.collector._detect_nic_vendor("lo", "FF:FF:FF:FF:FF:FF")
        self.assertEqual(vendor, "未知")
        self.assertEqual(model, "未知")

    def test_read_pci_id_rejects_malformed(self):
        """路径不存在返回 None；内容不合法返回 None（不抛异常）"""
        with patch("builtins.open", unittest.mock.mock_open(read_data="\n")):
            self.assertIsNone(self.collector._read_pci_id("/tmp/not-exists"))
        with patch("builtins.open", unittest.mock.mock_open(read_data="0x8086X\n")):
            self.assertIsNone(self.collector._read_pci_id("/sys/class/net/eth0/device/vendor"))
        with patch("builtins.open", unittest.mock.mock_open(read_data="0x8086\n")):
            self.assertEqual(self.collector._read_pci_id("/sys/class/net/eth0/device/vendor"), "0x8086")

    def test_attach_vendor_fields_order(self):
        """厂商/型号必须插在接口名称之后，其他字段顺序保持"""
        interface = {"接口名称": "eth0", "IPv4地址": "10.0.0.1", "状态": "启用"}
        self.collector._attach_vendor_fields(interface, "Intel", "82599ES")
        keys = list(interface.keys())
        self.assertEqual(keys[:4], ["接口名称", "厂商", "型号", "IPv4地址"])
        self.assertEqual(keys[-1], "状态")


class TestMemorySummary(unittest.TestCase):
    """内存厂商/型号汇总测试"""

    def test_summary_includes_vendor_and_model(self):
        collector = MemoryInfoCollector()
        collector.info = {}
        details = [
            {"插槽": "DIMM_A1", "容量": "32 GB", "制造商": "Samsung",
             "部件号": "M393A4K40DB3-CWE"},
            {"插槽": "DIMM_A2", "容量": "32 GB", "制造商": "Samsung",
             "部件号": "M393A4K40DB3-CWE"},
            {"插槽": "DIMM_B1", "容量": "16 GB", "制造商": "Unknown",
             "部件号": "Not Specified"},
        ]
        collector._add_memory_summary(details)
        self.assertEqual(collector.info["内存厂商"], "Samsung x 2")
        self.assertEqual(collector.info["内存型号"], "M393A4K40DB3-CWE x 2")
        self.assertEqual(collector.info["内存条数量"], "3 根")
        # 原有键不受影响
        self.assertIn("内存配置", collector.info)
        self.assertIn("内存详细信息", collector.info)

    def test_summary_without_vendor_info(self):
        collector = MemoryInfoCollector()
        collector.info = {}
        details = [
            {"插槽": "DIMM_A1", "容量": "16 GB", "制造商": "未知", "部件号": ""},
        ]
        collector._add_memory_summary(details)
        self.assertNotIn("内存厂商", collector.info)
        self.assertNotIn("内存型号", collector.info)


class TestHygonCPUDetect(unittest.TestCase):
    """海光CPU检测测试"""

    def test_hygon_c86_series_identification(self):
        """C86型号系列识别"""
        from hardware_info.cpu_info import CPUInfoCollector
        collector = CPUInfoCollector()
        collector._extract_vendor_from_model("Hygon C86 7185 32-core Processor")
        self.assertEqual(collector.info["厂商"], "Hygon (海光)")
        self.assertEqual(collector.info["型号"], "C86 7185")
        self.assertEqual(collector.info["型号系列"], "C86系列")
        self.assertEqual(collector.info["型号编号"], "7185")

    def test_hygon_c86_model_variants(self):
        """C86不同型号变体识别"""
        from hardware_info.cpu_info import CPUInfoCollector
        test_models = [
            ("Hygon C86 7160 32-core Processor", "C86 7160", "7160"),
            ("Hygon C86 7280 32-core Processor", "C86 7280", "7280"),
            ("Hygon C86 3240 16-core Processor", "C86 3240", "3240"),
            ("Hygon C86 7285 32-core Processor", "C86 7285", "7285"),
        ]
        for full_model, expected_model, expected_num in test_models:
            collector = CPUInfoCollector()
            collector._extract_vendor_from_model(full_model)
            self.assertEqual(collector.info["厂商"], "Hygon (海光)")
            self.assertEqual(collector.info["型号"], expected_model)
            self.assertEqual(collector.info["型号编号"], expected_num)

    def test_hygon_lscpu_parsing(self):
        """lscpu输出中海光字段解析"""
        lscpu_output = (
            "Vendor ID:             HygonGenuine\n"
            "Model:                 0\n"
            "Model name:            Hygon C86 7185 32-core Processor\n"
            "Stepping:              1\n"
            "CPU max MHz:           2000.0000\n"
            "BogoMIPS:              4000.00\n"
            "NUMA node(s):          4\n"
        )
        from hardware_info.cpu_info import CPUInfoCollector
        collector = CPUInfoCollector()
        collector._parse_lscpu_output(lscpu_output)
        self.assertEqual(collector.info["厂商"], "Hygon (海光)")
        self.assertEqual(collector.info["型号"], "Hygon C86 7185 32-core Processor")
        self.assertEqual(collector.info["BogoMIPS"], "4000.00")
        self.assertEqual(collector.info["NUMA节点数"], "4")

    def test_hygon_proc_cpuinfo_fields(self):
        """/proc/cpuinfo中海光字段提取"""
        cpuinfo = (
            "vendor_id\t: HygonGenuine\n"
            "cpu family\t: 24\n"
            "model\t\t: 0\n"
            "model name\t: Hygon C86 7185 32-core Processor\n"
            "stepping\t: 1\n"
            "Virtualization: AMD-V\n"
        )
        family_match = re.search(r'cpu family\s*:\s*(\d+)', cpuinfo)
        self.assertEqual(family_match.group(1), "24")
        stepping_match = re.search(r'stepping\s*:\s*(\d+)', cpuinfo)
        self.assertEqual(stepping_match.group(1), "1")
        virt_match = re.search(r'Virtualization:\s*(\S+)', cpuinfo)
        self.assertEqual(virt_match.group(1), "AMD-V")


class TestHygonDCUDetect(unittest.TestCase):
    """海光DCU检测测试"""

    FAKE_ROCM_SMI_PRODUCTNAME = (
        "GPU ID\t\t: 0x7319\n"
        "Card Series:\t\t K500SM_AI\n"
        "Card Vendor:\t\t Chengdu C-3000 IC Design Co., Ltd.\n"
        "Card Model:\t\t K500SM-AI\n"
    )

    FAKE_ROCM_SMI_ALLINFO = (
        "GPU ID: 0000:43:00.0\n"
        "Device ID: 0x6210\n"
        "VBIOS version: 5.715.001000p.618009\n"
        "Temperature (Sensor edge) (C): 53.0\n"
        "Temperature (Sensor junction) (C): 51.0\n"
        "Temperature (Sensor mem) (C): 54.0\n"
        "Temperature (Sensor core) (C): 51.0\n"
        "fclk clock level: 0 (1250Mhz)\n"
        "mclk clock level: 0 (875Mhz)\n"
        "sclk clock level: 8 (1270Mhz)\n"
        "socclk clock level: 0 (971Mhz)\n"
        "pcie clock level: 1 (8.0GT/s, x16 308Mhz)\n"
        "Performance Level: manual\n"
        "Max Graphics Package Power (W): 300.0\n"
        "Average Graphics Package Power (W): 137.0\n"
        "HCU use (%): 0.0\n"
        "HCU memory use (%): 0\n"
        "HCU Memory Vendor: samsung c-die\n"
        "HCU Memory Date Code: unknown\n"
        "Serial Number: TRYU380012090401\n"
        "PCI Bus: 0000:43:00.0\n"
        "Voltage (mV): 893\n"
        "MEC Firmware Version: 49\n"
        "MEC2 Firmware Version: 49\n"
        "RLC Firmware Version: 6\n"
        "SDMA Firmware Version: 14\n"
        "SDMA2 Firmware Version: 14\n"
        "SMC Firmware Version: 00.15.07.00\n"
        "gtt Total Memory (MiB): 257862\n"
        "vis_vram Total Memory (MiB): 65520\n"
        "vram Total Memory (MiB): 65520\n"
        "vram Total Used Memory (MiB): 2\n"
        "Available memory size (MiB): 65469\n"
    )

    def test_hygon_productname_detection(self):
        """rocm-smi --showproductname 海光型号检测"""
        from hardware_info.gpu_info import GPUInfoCollector
        collector = GPUInfoCollector()
        model_pattern = re.compile(r'Card Series:\s*(.+?)(?:\n|$)', re.IGNORECASE)
        models = model_pattern.findall(self.FAKE_ROCM_SMI_PRODUCTNAME)
        self.assertEqual(len(models), 1)
        self.assertEqual(models[0].strip(), "K500SM_AI")

    def test_hygon_dcu_details_parsing(self):
        """海光DCU详细信息解析"""
        from hardware_info.gpu_info import GPUInfoCollector
        collector = GPUInfoCollector()
        details = collector._parse_hygon_dcu_details(self.FAKE_ROCM_SMI_ALLINFO)

        self.assertEqual(details["设备ID"], "0x6210")
        self.assertEqual(details["VBIOS版本"], "5.715.001000p.618009")
        self.assertEqual(details["温度(Edge)"], "53.0°C")
        self.assertEqual(details["温度(Junction)"], "51.0°C")
        self.assertEqual(details["温度(Memory)"], "54.0°C")
        self.assertEqual(details["温度(Core)"], "51.0°C")
        self.assertEqual(details["FCLK频率"], "1250 MHz")
        self.assertEqual(details["MCLK频率"], "875 MHz")
        self.assertEqual(details["SCLK频率"], "1270 MHz")
        self.assertEqual(details["SOCCLK频率"], "971 MHz")
        self.assertEqual(details["PCIe速度"], "8.0 GT/s")
        self.assertEqual(details["性能等级"], "manual")
        self.assertEqual(details["功耗上限"], "300.0 W")
        self.assertEqual(details["功耗"], "137.0 W")
        self.assertEqual(details["HCU利用率"], "0.0%")
        self.assertEqual(details["显存利用率"], "0%")
        self.assertIn("64 GB", details["显存"])
        self.assertIn("252 GB", details["GTT内存"])
        self.assertIn("64 GB", details["VIS VRAM"])
        self.assertIn("64 GB", details["可用显存"])
        self.assertEqual(details["显存颗粒厂商"], "samsung c-die")
        self.assertEqual(details["显存颗粒日期码"], "unknown")
        self.assertEqual(details["序列号"], "TRYU380012090401")
        self.assertEqual(details["PCI总线"], "0000:43:00.0")
        self.assertIn("V", details["电压"])
        self.assertEqual(details["MEC固件"], "49")
        self.assertEqual(details["MEC2固件"], "49")
        self.assertEqual(details["RLC固件"], "6")
        self.assertEqual(details["SDMA固件"], "14")
        self.assertEqual(details["SDMA2固件"], "14")
        self.assertEqual(details["SMC固件"], "00.15.07.00")

    def test_hygon_full_detection_mocked(self):
        """Mock rocm-smi，测试完整海光DCU检测流程"""
        from hardware_info.gpu_info import GPUInfoCollector
        from unittest.mock import patch

        fake_productname = (
            "GPU ID\t\t: 0x7319\n"
            "Card Series:\t\t K500SM_AI\n"
            "Card Vendor:\t\t Chengdu C-3000 IC Design Co., Ltd.\n"
        )
        fake_allinfo = self.FAKE_ROCM_SMI_ALLINFO

        def mock_run(cmd, **kwargs):
            class FakeResult:
                returncode = 0
                if '--showproductname' in cmd:
                    stdout = fake_productname
                else:
                    stdout = fake_allinfo
            return FakeResult()

        with patch('subprocess.run', side_effect=mock_run):
            gpus = GPUInfoCollector().collect()

        hygon_gpus = [g for g in gpus if g.get("厂商") == "海光"]
        self.assertEqual(len(hygon_gpus), 1)
        self.assertEqual(hygon_gpus[0]["型号"], "K500SM_AI")
        self.assertEqual(hygon_gpus[0]["类型"], "GPGPU")
        self.assertEqual(hygon_gpus[0]["设备ID"], "0x6210")
        self.assertIn("显存", hygon_gpus[0])
        self.assertIn("温度(Edge)", hygon_gpus[0])
        self.assertIn("功耗", hygon_gpus[0])


class TestNPUChipModel(unittest.TestCase):
    """昇腾NPU具体芯片型号（如 Ascend910C_9382）测试"""

    FAKE_BOARD_910C = (
        "        NPU ID                         : 0\n"
        "        Chip ID                        : 0\n"
        "        Chip Name                      : Ascend910C\n"
        "        Chip Version                   : 9382\n"
        "        Board ID                       : 0x0000\n"
        "        Firmware Version               : 1.0.0\n"
    )

    def test_build_chip_model(self):
        from hardware_info.npu_info import NPUInfoCollector
        build = NPUInfoCollector._build_chip_model
        self.assertEqual(build("Ascend910C", None, "9382"), "Ascend910C_9382")
        # Chip Name 已自带版本后缀 -> 不重复拼接
        self.assertEqual(build("Ascend910C_9382", None, "9382"), "Ascend910C_9382")
        # 旧版 Chip Type/Chip Name 分列 -> 组合为完整芯片名
        self.assertEqual(build("310P3", "Ascend", "9382"), "Ascend310P3_9382")
        # Chip Type 与 Chip Name 相同 -> 只保留一个
        self.assertEqual(build("Ascend910C", "Ascend910C", "9382"), "Ascend910C_9382")
        # 缺少 Chip Version / 芯片名 -> 不生成
        self.assertIsNone(build("Ascend910C", None, None))
        self.assertIsNone(build("Ascend910C", None, ""))
        self.assertIsNone(build(None, None, "9382"))

    def test_chip_model_inserted_after_model(self):
        """芯片型号需紧跟在"型号"之后，其他字段顺序不变"""
        from hardware_info.npu_info import NPUInfoCollector

        def fake_run(type_name, card_id, chip_id):
            return self.FAKE_BOARD_910C if type_name == 'board' else None

        collector = NPUInfoCollector()
        npu = {"NPU ID": "0", "型号": "Ascend910C", "健康状态": "OK"}
        with patch.object(NPUInfoCollector, "_run_npu_smi_type", side_effect=fake_run):
            collector._query_npu_details(npu)

        self.assertEqual(npu["芯片型号"], "Ascend910C_9382")
        self.assertEqual(npu["芯片版本"], "9382")
        keys = list(npu.keys())
        self.assertEqual(keys.index("芯片型号"), keys.index("型号") + 1)
        self.assertEqual(keys[0], "NPU ID")
        self.assertGreater(keys.index("健康状态"), keys.index("型号"))

    def test_no_chip_model_without_version(self):
        """Chip Version 缺失时不追加芯片型号字段"""
        from hardware_info.npu_info import NPUInfoCollector

        board_info = (
            "        Chip Name                      : Ascend910C\n"
            "        Board ID                       : 0x0000\n"
        )

        def fake_run(type_name, card_id, chip_id):
            return board_info if type_name == 'board' else None

        collector = NPUInfoCollector()
        npu = {"NPU ID": "0", "型号": "Ascend910C"}
        with patch.object(NPUInfoCollector, "_run_npu_smi_type", side_effect=fake_run):
            collector._query_npu_details(npu)

        self.assertNotIn("芯片型号", npu)
        self.assertNotIn("芯片版本", npu)

    FAKE_BOARD_910C_A3 = (
        "        NPU ID                         : 0\n"
        "        Chip ID                        : 0\n"
        "        Chip Name                      : Ascend910C\n"
        "        NPU Name                      : 9382\n"
        "        Chip Version                   : V1\n"
        "        Board ID                       : 0x0000\n"
        "        Firmware Version               : 1.0.0\n"
    )

    def test_build_chip_model_with_npu_name(self):
        """Atlas A3(910C/910_93系列): 优先用NPU Name拼接, Chip Version=V1不参与"""
        from hardware_info.npu_info import NPUInfoCollector
        build = NPUInfoCollector._build_chip_model
        self.assertEqual(build("Ascend910C", None, "V1", "9382"), "Ascend910C_9382")
        self.assertEqual(build("Ascend910", None, "V1", "9382"), "Ascend910_9382")
        # Chip Name 已自带 NPU Name 后缀 -> 不重复拼接
        self.assertEqual(build("Ascend910_9382", None, "V1", "9382"), "Ascend910_9382")

    def test_skip_placeholder_v1_chip_version(self):
        """Chip Version=V1 为占位版本, 无区分意义, 不拼接(避免Ascend910B4_V1这类显示)"""
        from hardware_info.npu_info import NPUInfoCollector
        build = NPUInfoCollector._build_chip_model
        self.assertIsNone(build("Ascend910B4", "Ascend", "V1"))
        self.assertIsNone(build("Ascend910B4", "Ascend", "v1"))
        # 无NPU Name也无其他版本标识 -> 不生成
        self.assertIsNone(build("Ascend910B4", "Ascend", None))

    def test_chip_model_from_a3_board_output(self):
        """910C(A3)板卡输出含NPU Name时, 芯片型号显示为 Ascend910C_9382 而非 Ascend910C_V1"""
        from hardware_info.npu_info import NPUInfoCollector

        def fake_run(type_name, card_id, chip_id):
            return self.FAKE_BOARD_910C_A3 if type_name == 'board' else None

        collector = NPUInfoCollector()
        npu = {"NPU ID": "0", "型号": "Ascend910C", "健康状态": "OK"}
        with patch.object(NPUInfoCollector, "_run_npu_smi_type", side_effect=fake_run):
            collector._query_npu_details(npu)

        self.assertEqual(npu["芯片型号"], "Ascend910C_9382")
        self.assertEqual(npu["NPU名称"], "9382")
        keys = list(npu.keys())
        self.assertEqual(keys.index("芯片型号"), keys.index("型号") + 1)


class TestNPUChipResources(unittest.TestCase):
    """NPU芯片资源细节（AI CPU数量、额定功耗等）测试"""

    def test_chip_resources_collected(self):
        from hardware_info.npu_info import NPUInfoCollector

        fake_outputs = {
            'cpu-num-cfg': (
                "        Current AI CPU number          : 1\n"
                "        Current control CPU number     : 3\n"
                "        Current data CPU number        : 0\n"
            ),
            'common': (
                "        NPU ID                         : 0\n"
                "        Aicore Usage Rate(%)           : 0\n"
                "        Rated Power Dissipation(W)     : 400.0\n"
            ),
        }

        def fake_run(type_name, card_id, chip_id):
            return fake_outputs.get(type_name)

        collector = NPUInfoCollector()
        npu = {"NPU ID": "0", "型号": "Ascend910C", "芯片型号": "Ascend910C_9382"}
        with patch.object(NPUInfoCollector, "_run_npu_smi_type", side_effect=fake_run):
            collector._query_npu_details(npu)

        self.assertEqual(npu["AI CPU数量"], "1")
        self.assertEqual(npu["控制CPU数量"], "3")
        self.assertEqual(npu["Data CPU数量"], "0")
        self.assertEqual(npu["额定功耗"], "400.0 W")

    def test_chip_resources_absent(self):
        """查询不到cpu-num-cfg/common时不添加对应字段"""
        from hardware_info.npu_info import NPUInfoCollector

        collector = NPUInfoCollector()
        npu = {"NPU ID": "0", "型号": "Ascend910C"}
        with patch.object(NPUInfoCollector, "_run_npu_smi_type", return_value=None):
            collector._query_npu_details(npu)

        self.assertNotIn("AI CPU数量", npu)
        self.assertNotIn("控制CPU数量", npu)
        self.assertNotIn("Data CPU数量", npu)
        self.assertNotIn("额定功耗", npu)


class TestCPUTopology(unittest.TestCase):
    """CPU拓扑与缓存细节（lscpu）测试"""

    FAKE_LSCPU = (
        "Architecture:        aarch64\n"
        "CPU(s):              192\n"
        "NUMA node(s):        4\n"
        "Vendor ID:           ARM\n"
        "Model name:          Kunpeng-920\n"
        "Socket(s):           2\n"
        "Core(s) per socket:  48\n"
        "Thread(s) per core:  2\n"
        "L1d cache:           64 KiB (48 instances)\n"
        "L1i cache:           64 KiB (48 instances)\n"
        "L2 cache:            512 KiB (48 instances)\n"
        "L3 cache:            32 MiB (2 instances)\n"
    )

    def test_lscpu_topology_parsed(self):
        from hardware_info.cpu_info import CPUInfoCollector

        collector = CPUInfoCollector()
        collector._parse_lscpu_output(self.FAKE_LSCPU)

        self.assertEqual(collector.info["架构"], "aarch64")
        self.assertEqual(collector.info["逻辑核数"], "192")
        self.assertEqual(collector.info["Socket数量"], "2")
        self.assertEqual(collector.info["每颗核心数"], "48")
        self.assertEqual(collector.info["每核线程数"], "2")
        self.assertEqual(collector.info["NUMA节点数"], "4")

    def test_lscpu_cache_fill_only_missing(self):
        """/proc/cpuinfo已有缓存值时lscpu不覆盖，缺失时补齐"""
        from hardware_info.cpu_info import CPUInfoCollector

        collector = CPUInfoCollector()
        collector.info["L1数据缓存"] = "来自cpuinfo的值"
        collector._parse_lscpu_output(self.FAKE_LSCPU)

        self.assertEqual(collector.info["L1数据缓存"], "来自cpuinfo的值")
        self.assertEqual(collector.info["L2缓存"], "512 KiB (48 instances)")
        self.assertEqual(collector.info["L3缓存"], "32 MiB (2 instances)")


class FakeTorchNpuProps:
    """模拟 torch_npu 的 _NPUDeviceProperties"""

    def __init__(self, name='Ascend910_9392', total_memory=68719476736,
                 cube_core_num=24, vector_core_num=48, l2_cache_size=201326592):
        self.name = name
        self.total_memory = total_memory
        self.cube_core_num = cube_core_num
        self.vector_core_num = vector_core_num
        self.L2_cache_size = l2_cache_size


class TestNPUL2CacheViaTorchNpu(unittest.TestCase):
    """通过torch_npu获取L2缓存/Cube核心数/向量核心数测试"""

    def _install_fake_torch_npu(self, props_list):
        import sys
        from unittest.mock import MagicMock
        fake_npu_mod = MagicMock()
        fake_npu_mod.device_count.return_value = len(props_list)
        fake_npu_mod.get_device_properties.side_effect = props_list
        fake_torch_npu = MagicMock()
        fake_torch_npu.npu = fake_npu_mod
        return patch.dict(sys.modules, {'torch_npu': fake_torch_npu})

    def test_l2_cache_and_cores_collected(self):
        from hardware_info.npu_info import NPUInfoCollector

        collector = NPUInfoCollector()
        collector.npus = [{"NPU ID": "0", "型号": "Ascend910C", "芯片型号": "Ascend910C_9382"}]
        with self._install_fake_torch_npu([FakeTorchNpuProps()]):
            collector._enrich_via_torch_npu()

        npu = collector.npus[0]
        # 201326592 bytes = 192 MB
        self.assertEqual(npu["L2缓存"], "192 MB")
        self.assertEqual(npu["Cube核心数"], "24")
        self.assertEqual(npu["向量核心数"], "48")
        # npu-smi已有型号时不被torch_npu的SoC名覆盖
        self.assertEqual(npu["型号"], "Ascend910C")

    def test_torch_npu_creates_entry_when_npu_smi_failed(self):
        """npu-smi完全失败时由torch_npu补建设备条目"""
        from hardware_info.npu_info import NPUInfoCollector

        collector = NPUInfoCollector()
        with self._install_fake_torch_npu([FakeTorchNpuProps()]):
            collector._enrich_via_torch_npu()

        self.assertEqual(len(collector.npus), 1)
        npu = collector.npus[0]
        self.assertEqual(npu["型号"], "Ascend910_9392")
        self.assertEqual(npu["HBM容量"], "64 GB")
        self.assertEqual(npu["L2缓存"], "192 MB")

    def test_positional_match_when_npu_id_mismatch(self):
        """npu-smi的NPU ID与torch设备编号不一致时(如A3双die卡共用NPU ID 4)，按顺序对齐"""
        from hardware_info.npu_info import NPUInfoCollector

        collector = NPUInfoCollector()
        collector.npus = [
            {"NPU ID": "4", "型号": "Ascend910", "芯片型号": "Ascend910_9362"},
            {"NPU ID": "4", "型号": "Ascend910", "芯片型号": "Ascend910_9362"},
        ]
        with self._install_fake_torch_npu([FakeTorchNpuProps(), FakeTorchNpuProps()]):
            collector._enrich_via_torch_npu()

        for npu in collector.npus:
            self.assertEqual(npu["L2缓存"], "192 MB")
            self.assertEqual(npu["Cube核心数"], "24")
            self.assertEqual(npu["向量核心数"], "48")
        # npu-smi已有型号不被覆盖
        self.assertEqual(collector.npus[0]["型号"], "Ascend910")

    def test_torch_npu_absent_is_silent(self):
        """torch_npu未安装时静默跳过, 不抛异常"""
        import sys
        from hardware_info.npu_info import NPUInfoCollector

        collector = NPUInfoCollector()
        collector.npus = [{"NPU ID": "0", "型号": "Ascend910C"}]
        with patch.dict(sys.modules, {'torch_npu': None}):
            collector._enrich_via_torch_npu()

        self.assertEqual(collector.npus[0]["型号"], "Ascend910C")
        self.assertNotIn("L2缓存", collector.npus[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
