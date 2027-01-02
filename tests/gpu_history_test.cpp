// SPDX-License-Identifier: Apache-2.0
// Collect many samples from the simulated NVML without a GPU box: histories must stay bounded.
#include "btop_shared.hpp"
#include "btop_tools.hpp"
#include <cstdlib>
#include <fstream>
#include <iostream>

namespace Gpu::Nvml { bool init(); }

static void check(bool result, const char* message) {
	if (not result) { std::cerr << message << '\n'; std::exit(1); }
}

int main(int argc, char** argv) {
	check(argc == 2, "usage: gpu_history_test CONTROL_FILE");
	const auto control = [&](const char* text) { std::ofstream(argv[1]) << text; };
	control("gpus=8\n");
	setenv("FAKE_NVML", argv[1], 1);
	check(Gpu::Nvml::init(), "simulated NVML must load");
	Term::width = 100;
	Gpu::width = 0;
	for (int i = 0; i < 250; ++i) Gpu::collect();
	const auto& gpus = Gpu::collect();
	check(gpus.size() == 8, "all simulated GPUs must be listed");
	for (const auto& gpu : gpus) {
		for (const auto& [name, values] : gpu.gpu_percent)
			check(values.size() <= 200, "GPU history grows without a GPU box");
		check(gpu.temp.size() <= 18 and gpu.mem_utilization_percent.size() <= 100, "GPU history grows without a GPU box");
	}
	for (const auto& [name, values] : Gpu::shared_gpu_percent)
		check(values.size() <= 200, "shared GPU history grows without a GPU box");

	check(Gpu::shared_gpu_percent.at("gpu-average").back() == 54, "average over all GPUs");
	control("gpus=8\nlost=0xf0\n");
	Gpu::collect();
	check(Gpu::shared_gpu_percent.at("gpu-average").back() == 52, "lost GPUs must not count in the average");
	Gpu::Nvml::shutdown();
}
