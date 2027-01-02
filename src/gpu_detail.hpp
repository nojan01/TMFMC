// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <algorithm>
#include <array>
#include <charconv>
#include <cmath>
#include <deque>
#include <map>
#include <optional>
#include <sstream>
#include <string>
#include <vector>

namespace GpuDetail {
struct Metric {
	std::optional<double> value;
	std::string reason, unit;
	std::deque<std::optional<double>> history;
};
struct Process {
	std::string pid, name, memory, engines;
};
struct Device {
	std::string id, name, source, status;
	bool present = true;
	std::map<std::string, Metric> metrics;
	std::map<std::string, std::string> info;
	std::vector<Process> processes;
};

inline constexpr int max_graph_width = 1000;
inline constexpr size_t history_limit = max_graph_width * 2;

inline const std::array<std::string, 9> metric_keys{
	"util_gpu", "vram", "temp", "power_w", "sm_clock", "util_mem", "enc", "dec", "video"};
inline const std::array<std::string, 9> metric_names{
	"GPU activity", "GPU memory", "Temperature", "Power", "GPU clock",
	"Memory activity", "Video encoder", "Video decoder", "Unified video"};

inline std::optional<double> numeric(const std::string& text) {
	double value = 0;
	const auto* end = text.data() + text.size();
	const auto [ptr, error] = std::from_chars(text.data(), end, value);
	if (error == std::errc{} and ptr == end and std::isfinite(value) and value >= 0) return value;
	return {};
}

inline std::vector<std::string> wrap_text(const std::string& text, size_t width) {
	std::vector<std::string> lines;
	if (width == 0) return lines;
	size_t start = 0;
	while (start < text.size()) {
		size_t count = std::min(width, text.size() - start);
		if (start + count < text.size()) {
			auto space = text.rfind(' ', start + count);
			if (space != std::string::npos and space >= start and space < start + count)
				count = space - start + 1;
		}
		lines.push_back(text.substr(start, count));
		start += count;
	}
	return lines;
}

// Seconds without a frame after which the collector counts as not responding. Starting Python and
// reading many GPUs takes longer than a regular sample, and slow drivers stretch the interval.
inline double response_limit(bool has_frame, double interval) {
	return has_frame ? std::clamp(interval * 3.0, 5.0, 30.0) : 15.0;
}

// Actual rate, which is below one sample per second if the GPUs answer slowly.
inline std::string sample_rate(double interval) {
	if (interval < 1.15) return "1 sample/s";
	const auto tenths = static_cast<long>(std::round(interval * 10));
	return "1 sample/" + std::to_string(tenths / 10) + "." + std::to_string(tenths % 10) + " s";
}

struct ChartLayout {
	int per_page = 0, pages = 0, page = 0;
	std::vector<int> graph_heights;
};

inline ChartLayout chart_layout(int available, int count, int requested_page) {
	ChartLayout layout;
	if (available < 7 or count <= 0) return layout;
	layout.per_page = std::min(count, std::max(1, available / 9));
	layout.pages = (count + layout.per_page - 1) / layout.per_page;
	layout.page = std::clamp(requested_page, 0, layout.pages - 1);
	const int visible = std::min(layout.per_page, count - layout.page * layout.per_page);
	const int usable = std::min(available, visible * 304);
	const int base = usable / visible, extra = usable % visible;
	for (int i = 0; i < visible; ++i)
		layout.graph_heights.push_back(base + (i < extra) - 4);
	return layout;
}

// Only complete, validated frames replace the display. Unknown samples stay gaps.
class Decoder {
	std::map<std::string, Device> pending;
	Device* current = nullptr;
	bool in_frame = false;
	std::string pending_status;
public:
	std::map<std::string, Device> devices;
	std::string status;
	bool invalid_frame = false;
	bool has_frame = false;
	void reset() { pending.clear(); current = nullptr; in_frame = false; }
	void reject() { reset(); invalid_frame = true; }
	bool line(const std::string& text) {
		if (text.size() > 8192) { reject(); return false; }
		for (unsigned char c : text)
			if ((c < 32 and c != '\t') or c >= 127) { reject(); return false; }
		std::vector<std::string> fields;
		size_t offset = 0;
		while (true) {
			auto end = text.find('\t', offset);
			fields.push_back(text.substr(offset, end - offset));
			if (end == std::string::npos) break;
			offset = end + 1;
		}
		if (text == "T\t1") {
			reset(); in_frame = true; pending_status.clear(); return false;
		}
		if (not in_frame) { reject(); return false; }
		if (fields[0] == "G" and fields.size() == 5 and not current
			and not fields[1].empty() and not pending.contains(fields[1]) and pending.size() < 128) {
			current = &pending[fields[1]];
			current->id = fields[1]; current->name = fields[2];
			current->source = fields[3]; current->status = fields[4];
		} else if (fields[0] == "M" and fields.size() == 5 and current
			and std::find(metric_keys.begin(), metric_keys.end(), fields[1]) != metric_keys.end()
			and not current->metrics.contains(fields[1])) {
			auto value = numeric(fields[2]);
			if (not value and fields[2] != "?") { reject(); return false; }
			current->metrics[fields[1]] = {value, fields[3], fields[4], {}};
		} else if (fields[0] == "I" and fields.size() == 3 and current and current->info.size() < 64) {
			current->info[fields[1]] = fields[2];
		} else if (fields[0] == "P" and fields.size() == 5 and current and current->processes.size() < 1024) {
			current->processes.push_back({fields[1], fields[2], fields[3], fields[4]});
		} else if (text == "E" and current and current->metrics.size() == metric_keys.size()) {
			current = nullptr;
		} else if (fields[0] == "S" and fields.size() == 2 and not current) {
			pending_status = fields[1];
		} else if (text == "Z" and not current) {
			for (auto& [id, old] : devices) {
				if (not pending.contains(id)) {
					old.present = false;
					old.status.clear();
					old.info.clear();
					old.processes.clear();
					for (auto& [key, metric] : old.metrics) {
						metric.value.reset();
						metric.reason.clear();
						metric.history.push_back({});
						while (metric.history.size() > history_limit) metric.history.pop_front();
					}
				}
			}
			for (auto& [id, device] : pending) {
				auto previous = devices.find(id);
				for (auto& [key, metric] : device.metrics) {
					if (previous != devices.end()) {
						const auto& old = previous->second.metrics.at(key);
						// A gap carries no unit conversion, even if capacity also vanished.
						if (key == "vram" and not metric.value) metric.unit = old.unit;
						if (old.unit == metric.unit) metric.history = old.history;
					}
					metric.history.push_back(metric.value);
					while (metric.history.size() > history_limit) metric.history.pop_front();
				}
				devices[id] = std::move(device);
			}
			status = pending_status;
			has_frame = true;
			reset();
			return true;
		} else reject();
		return false;
	}
};

inline std::string utf8_braille(unsigned int mask) {
	unsigned int cp = 0x2800 + mask;
	return {char(0xe0 | (cp >> 12)), char(0x80 | ((cp >> 6) & 63)), char(0x80 | (cp & 63))};
}

inline std::vector<std::string> braille(const std::deque<std::optional<double>>& data,
	int width, int height, double maximum) {
	if (width < 1 or height < 1 or width > max_graph_width or height > 300) return {};
	const int pixels = width * 2, rows = height * 4;
	std::vector<std::vector<unsigned int>> dots(height, std::vector<unsigned int>(width));
	const size_t count = std::min(data.size(), size_t(pixels));
	// Keep the newest samples at one dot per sample on narrow terminals.
	// Stretch shorter histories over wide terminals without filling missing values.
	const std::array<std::array<unsigned int, 4>, 2> bits{{{1, 2, 4, 64}, {8, 16, 32, 128}}};
	for (int x = 0; count > 0 and x < pixels; ++x) {
		if (count == 1 and x != pixels - 1) continue;
		const size_t i = size_t(x) * count / size_t(pixels);
		const auto& value = data[data.size() - count + i];
		if (not value) continue;
		const int y = rows - 1 - int(std::round(std::clamp(*value / std::max(maximum, 1.0), 0.0, 1.0) * (rows - 1)));
		for (int dot_y = y; dot_y < rows; ++dot_y)
			dots[dot_y / 4][x / 2] |= bits[x % 2][dot_y % 4];
	}
	std::vector<std::string> out(height);
	for (int y = 0; y < height; ++y)
		for (int x = 0; x < width; ++x) out[y] += utf8_braille(dots[y][x]);
	return out;
}

extern bool active;
void open(const std::string& id = "");
bool input(const std::string& key);
std::string draw(bool redraw);
void shutdown();
}
