// SPDX-License-Identifier: Apache-2.0
#include "../src/gpu_detail.hpp"
#include <clocale>
#include <cstdlib>
#include <iostream>

static void check(bool result, const char* message) {
	if (not result) { std::cerr << message << '\n'; std::exit(1); }
}

static void device(GpuDetail::Decoder& decoder, const std::string& id,
	const std::string& value = "0", const std::string& unit = "%") {
	decoder.line("G\t" + id + "\tGPU\ttest\t");
	for (const auto& key : GpuDetail::metric_keys)
		decoder.line("M\t" + key + "\t" + value + "\tpermission\t" + unit);
	decoder.line("E");
}

int main() {
	using namespace GpuDetail;
	Decoder memory;
	auto sample = [&](const std::string& value, const std::string& unit) {
		memory.line("T\t1");
		device(memory, "card", value, unit);
		check(memory.line("Z"), "memory frame");
	};
	sample("50", "%");
	sample("?", "MiB");
	sample("52", "%");
	const auto& vram = memory.devices.at("card").metrics.at("vram");
	check(vram.unit == "%" and vram.history == std::deque<std::optional<double>>{50, {}, 52},
		"missing VRAM and capacity must leave one gap in percentage history");
	sample("32", "MiB");
	check(memory.devices.at("card").metrics.at("vram").history.size() == 1,
		"real VRAM unit changes still reset the series");
	memory.line("T\t1");
	memory.line("G\tcard\tGPU\tDRM\told warning");
	memory.line("I\tmem_used\t12345678");
	memory.line("P\t123\tOldJob\t1048576\t3d=88.0%");
	for (const auto& key : metric_keys) memory.line("M\t" + key + "\t42\t\tMiB");
	memory.line("E");
	check(memory.line("Z"), "process frame");
	memory.line("T\t1");
	check(memory.line("Z"), "disconnect frame");
	const auto& offline = memory.devices.at("card");
	check(not offline.present and offline.status.empty() and offline.info.empty() and offline.processes.empty(),
		"offline GPU must drop process rows, old errors and dynamic device info");
	check(offline.metrics.at("vram").history == std::deque<std::optional<double>>{32, 42, {}},
		"disconnect must keep history and insert a gap");
	sample("17", "MiB");
	check(memory.devices.at("card").present and memory.devices.at("card").metrics.at("vram").history.size() == 4,
		"reconnected GPU should resume history");
	Decoder empty;
	check(not empty.has_frame, "inventory must start in loading state");
	empty.line("T\t1");
	check(not empty.has_frame, "partial empty frame must not finish loading");
	check(empty.line("Z") and empty.has_frame and empty.devices.empty(),
		"complete empty frame must finish loading");
	empty.line("T\t1");
	check(empty.line("Z") and empty.has_frame and empty.devices.empty(),
		"repeated empty frames must stay in the empty state");
	Decoder decoder;
	decoder.line("T\t1");
	device(decoder, "0000:01:00.0");
	check(decoder.devices.empty(), "partial frame must not publish");
	check(decoder.line("Z"), "complete frame must publish");
	check(decoder.devices.at("0000:01:00.0").metrics.at("temp").value == 0,
		"zero is a measured value");
	decoder.line("T\t1");
	device(decoder, "0000:01:00.0", "?");
	device(decoder, "0000:02:00.0", "42");
	decoder.line("Z");
	const auto& history = decoder.devices.at("0000:01:00.0").metrics.at("temp").history;
	check(history.size() == 2 and history.front() == 0 and not history.back(),
		"unknown must append a gap, not zero");
	check(decoder.devices.at("0000:02:00.0").metrics.at("temp").history.size() == 1,
		"independent PCI devices must not share history");
	decoder.line("T\t1");
	device(decoder, "0000:01:00.0", "5", "MiB");
	decoder.line("Z");
	check(decoder.devices.at("0000:01:00.0").metrics.at("temp").history.size() == 1,
		"unit changes must reset history");
	check(not decoder.devices.at("0000:02:00.0").present,
		"disconnected devices must be marked offline");
	check(not decoder.devices.at("0000:02:00.0").metrics.at("temp").value,
		"offline values must not remain current");
	for (int i = 0; i < int(history_limit) + 10; ++i) {
		decoder.line("T\t1");
		device(decoder, "0000:01:00.0", "7", "MiB");
		decoder.line("Z");
	}
	check(decoder.devices.at("0000:01:00.0").metrics.at("temp").history.size() == history_limit,
		"history must be bounded");
	decoder.line("T\t1");
	decoder.line("G\tbad\tGPU\ttest\t");
	decoder.line("M\ttemp\tnan\t\tC");
	check(not decoder.line("Z") and not decoder.devices.contains("bad"),
		"malformed numeric frames must not publish");
	decoder.line("T\t1");
	check(not decoder.line("G\tbad\tGPU\x1b[2J\ttest\t"), "reject terminal controls");
	check(not decoder.line("Z"), "invalid control frame must not publish");
	check(not numeric("1junk") and not numeric("inf") and not numeric("-1"),
		"reject non-finite, negative and trailing values");
	check(numeric("583.80078125") == 583.80078125 and numeric("1e-3") == 0.001,
		"parse protocol decimal and exponent values");
	check(response_limit(false, 1.0) == 15 and response_limit(true, 1.0) == 5,
		"starting Python may take longer than a regular sample");
	check(response_limit(true, 4.0) == 12 and response_limit(true, 60.0) == 30,
		"slow GPUs must not count as a stalled collector, but the wait is bounded");
	check(sample_rate(1.0) == "1 sample/s" and sample_rate(1.96) == "1 sample/2.0 s",
		"the chart must name the actual sample rate");
	for (const auto& text : {std::string("first second third fourth"), std::string(500, 'x')}) {
		for (size_t width : {size_t(5), size_t(19), size_t(78)}) {
			auto lines = wrap_text(text, width);
			std::string joined;
			for (const auto& line : lines) {
				check(not line.empty() and line.size() <= width, "wrapped line must fit");
				joined += line;
			}
			check(joined == text, "wrapping must preserve all status text");
		}
	}
	Decoder long_status;
	const std::string status(4096, 'x');
	long_status.line("T\t1");
	long_status.line("G\tgpu\tGPU\ttest\t" + status);
	for (const auto& key : metric_keys) long_status.line("M\t" + key + "\t?\t\t%");
	long_status.line("E");
	long_status.line("S\t" + status);
	check(long_status.line("Z") and long_status.devices.at("gpu").status == status
		and long_status.status == status, "long device and collector statuses must survive decoding");
	if (std::setlocale(LC_NUMERIC, "de_DE.UTF-8") or std::setlocale(LC_NUMERIC, "de_DE.utf8")) {
		Decoder german;
		german.line("T\t1");
		device(german, "0000:01:00.0", "583.80078125");
		check(german.line("Z") and german.devices.at("0000:01:00.0").metrics.at("vram").value == 583.80078125,
			"German locale must not reject decimal-point frames");
		check(not numeric("583,8"), "protocol must reject locale-specific decimal comma");
		std::setlocale(LC_NUMERIC, "C");
	}
	auto graph = braille({0, {}, 100}, 2, 1, 100);
	check(graph.size() == 1 and graph[0] == utf8_braille(192) + utf8_braille(184),
		"Braille must retain zero, a missing sample gap, and maximum");
	auto wide = braille({100, {}, 100}, 350, 1, 100);
	check(wide[0].size() == 1050 and wide[0].starts_with(utf8_braille(255))
		and wide[0].ends_with(utf8_braille(255)) and wide[0].find(utf8_braille(0)) != std::string::npos,
		"wide charts fill the terminal and preserve unavailable measurements");
	auto rising = braille({0, 100}, 1, 2, 100);
	check(rising[0] == utf8_braille(184) and rising[1] == utf8_braille(248),
		"readings must fill the graph from the baseline");
	auto flat = braille({40, {}, 40}, 3, 2, 100);
	check(flat[0] == utf8_braille(0) + utf8_braille(0) + utf8_braille(0)
		and flat[1] == utf8_braille(255) + utf8_braille(0) + utf8_braille(255),
		"filled values must stop at their height and preserve missing samples");
	check(braille({}, 0, 1, 100).empty(), "empty geometry must be safe");
	check(chart_layout(6, 9, 0).per_page == 0, "too little space must not show a chart");
	auto small = chart_layout(7, 9, 0);
	check(small.per_page == 1 and small.graph_heights == std::vector<int>{3},
		"small terminals must retain a minimum-sized graph");
	auto layout = chart_layout(25, 9, 1);
	check(layout.per_page == 2 and layout.pages == 5 and layout.page == 1
		and layout.graph_heights == std::vector<int>({9, 8}),
		"visible graphs must share available rows");
	auto last = chart_layout(25, 9, 20);
	check(last.page == 4 and last.graph_heights == std::vector<int>{21},
		"the final page must use available space and clamp its page");
	check(chart_layout(5000, 1, 0).graph_heights == std::vector<int>{300},
		"graph height must respect the renderer limit");
	std::cout << "GPU detail protocol/history/Braille checks passed\n";
}
