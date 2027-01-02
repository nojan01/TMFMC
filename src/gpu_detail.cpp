// SPDX-License-Identifier: Apache-2.0
#include "gpu_detail.hpp"
#include "btop_config.hpp"
#include "btop_draw.hpp"
#include "btop_input.hpp"
#include "btop_log.hpp"
#include "btop_theme.hpp"
#include "btop_tools.hpp"

#include <chrono>
#include <filesystem>
#include <fmt/format.h>
#include <thread>
#ifdef __linux__
#include <cerrno>
#include <csignal>
#include <cstring>
#include <fcntl.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>
extern char** environ;
#endif

namespace GpuDetail {
bool active = false;
static Decoder decoder;

// Detail text and Braille glyphs occupy one column each. Keep the column
// count separate from the byte length of UTF-8 and ANSI color sequences.
struct ScreenRow {
	std::string text;
	int columns = 0;

	void append(int col, const std::string& styled, int cells) {
		if (col > columns + 1) text.append(col - columns - 1, ' ');
		text += styled;
		columns = col - 1 + cells;
	}
};
static std::vector<ScreenRow> previous_rows;
static int previous_width = 0;

static std::string selected, buffer, error;
static int page = 0, mode = 0;
static auto last_sample = std::chrono::steady_clock::now();
static double sample_interval = 1.0; // Measured seconds between the last two frames
#ifdef __linux__
static pid_t child = -1;
static int output_fd = -1, error_fd = -1;
static std::string stderr_text;
// Collectors that did not even end after SIGKILL, i.e. blocked inside a driver call.
static std::vector<pid_t> abandoned;
static constexpr size_t max_abandoned = 4;

static bool reaped(pid_t pid, int* status = nullptr) {
	const auto waited = waitpid(pid, status, WNOHANG);
	return waited == pid or (waited < 0 and errno == ECHILD);
}

static bool reaped_within(pid_t pid, int milliseconds) {
	for (int waited = 0; not reaped(pid); waited += 25) {
		if (waited >= milliseconds) return false;
		std::this_thread::sleep_for(std::chrono::milliseconds(25));
	}
	return true;
}

static void reap_abandoned() {
	std::erase_if(abandoned, [](pid_t pid) { return reaped(pid); });
}
#endif

void shutdown() {
#ifdef __linux__
	if (child > 0) {
		kill(child, SIGTERM);
		if (not reaped_within(child, 500)) {
			kill(child, SIGKILL);
			// Never wait without limit: the kernel delays SIGKILL while a driver call is blocked.
			if (not reaped_within(child, 250)) {
				Logger::warning("GPU collector {} does not end, it is blocked in the GPU driver.", child);
				abandoned.push_back(child);
			}
		}
	}
	child = -1;
	if (output_fd >= 0) close(output_fd);
	if (error_fd >= 0) close(error_fd);
	output_fd = error_fd = -1;
#endif
}

static void start() {
	error.clear(); buffer.clear(); decoder = Decoder{};
#ifdef __linux__
	stderr_text.clear();
	reap_abandoned();
	if (abandoned.size() >= max_abandoned) {
		error = fmt::format("{} GPU collectors are blocked in the GPU driver; not starting another one.", abandoned.size());
		return;
	}
	// Absolute installed locations, plus a path relative to the build executable.
	std::error_code ec;
	auto exe = std::filesystem::read_symlink("/proc/self/exe", ec);
	std::vector<std::filesystem::path> candidates;
	if (not ec and exe.is_absolute()) {
		candidates.push_back(exe.parent_path().parent_path() / "collector/gpu_collector.py");
		candidates.push_back(exe.parent_path().parent_path() / "share/tmfmc/collector/gpu_collector.py");
	}
	candidates.emplace_back("/usr/share/tmfmc/collector/gpu_collector.py");
	std::string script;
	for (const auto& path : candidates)
		if (std::filesystem::is_regular_file(path, ec)) { script = path.string(); break; }
	if (script.empty()) { error = "GPU collector missing. Install the complete TMFMC package."; return; }
	int pipe_out[2], pipe_err[2];
	if (pipe2(pipe_out, O_CLOEXEC) != 0) { error = "Cannot create collector output pipe."; return; }
	if (pipe2(pipe_err, O_CLOEXEC) != 0) {
		close(pipe_out[0]); close(pipe_out[1]); error = "Cannot create collector error pipe."; return;
	}
	posix_spawn_file_actions_t actions;
	posix_spawn_file_actions_init(&actions);
	posix_spawn_file_actions_adddup2(&actions, pipe_out[1], STDOUT_FILENO);
	posix_spawn_file_actions_adddup2(&actions, pipe_err[1], STDERR_FILENO);
	posix_spawn_file_actions_addopen(&actions, STDIN_FILENO, "/dev/null", O_RDONLY, 0);
	auto parent_pid = std::to_string(getpid());
	const auto collector_python = std::filesystem::path(script).parent_path() / "python";
	std::string python = std::filesystem::exists(collector_python) ? collector_python.string() : "/usr/bin/python3";
	// -B: as root, Python would otherwise write bytecode files below /usr/share.
	std::array<char*, 8> args{python.data(), const_cast<char*>("-I"), const_cast<char*>("-B"),
		const_cast<char*>("-u"), script.data(), const_cast<char*>("--parent-pid"), parent_pid.data(), nullptr};
	int rc = posix_spawn(&child, args[0], &actions, nullptr, args.data(), environ);
	posix_spawn_file_actions_destroy(&actions);
	close(pipe_out[1]); close(pipe_err[1]);
	if (rc != 0) {
		close(pipe_out[0]); close(pipe_err[0]); child = -1;
		error = "Cannot start Python (Python 3.11+ required).";
		return;
	}
	output_fd = pipe_out[0]; error_fd = pipe_err[0];
	if (fcntl(output_fd, F_SETFL, O_NONBLOCK) == -1 or fcntl(error_fd, F_SETFL, O_NONBLOCK) == -1) {
		error = "Cannot configure nonblocking GPU collector pipes.";
		shutdown();
		return;
	}
	last_sample = std::chrono::steady_clock::now();
	sample_interval = 1.0;
#else
	error = "GPUTaskman detail collector is currently available on Linux only.";
#endif
}

void open(const std::string& id) {
	shutdown();
	previous_rows.clear();
	active = true; selected = id; mode = page = 0;
	start();
}

bool input(const std::string& key) {
	if (key == "escape" or key == "g" or key == "G") {
		active = false; shutdown(); return false;
	}
	if (key == "r") { shutdown(); start(); }
	if (key == "c" or key == "i" or key == "p") {
		mode = key == "c" ? 0 : key == "i" ? 1 : 2;
		page = 0;
	}
	if (key == "left" or key == "mouse_scroll_up") page = std::max(0, page - 1);
	if (key == "right" or key == "mouse_scroll_down") ++page;
	if (key == "tab" or key == "shift_tab" or key == "backtab") {
		std::vector<std::string> ids;
		for (const auto& [id, _] : decoder.devices) ids.push_back(id);
		if (not ids.empty()) {
			auto it = std::find(ids.begin(), ids.end(), selected);
			if (it == ids.end()) { selected = ids.front(); page = 0; return true; }
			int index = int(it - ids.begin());
			index = (index + int(ids.size()) + (key == "tab" ? 1 : -1)) % int(ids.size());
			selected = ids[index]; page = 0;
		}
	}
	if (key.starts_with("detail_device:")) { selected = key.substr(14); page = 0; }
	return true;
}

static std::string safe_text(std::string text) {
	for (auto& c : text) if (static_cast<unsigned char>(c) < 32 or static_cast<unsigned char>(c) >= 127) c = ' ';
	return text;
}

static void poll() {
#ifdef __linux__
	if (not abandoned.empty()) reap_abandoned();
	if (child < 0) return;
	char bytes[4096];
	// Bound work per refresh; a driver/worker cannot freeze the terminal render loop.
	for (int n = 0; n < 128; ++n) {
		ssize_t count = read(output_fd, bytes, sizeof bytes);
		if (count <= 0) break;
		buffer.append(bytes, size_t(count));
		size_t end;
		while ((end = buffer.find('\n')) != std::string::npos) {
			const bool first = not decoder.has_frame;
			if (decoder.line(buffer.substr(0, end))) {
				const auto now = std::chrono::steady_clock::now();
				if (not first) sample_interval = std::chrono::duration<double>(now - last_sample).count();
				last_sample = now;
			}
			buffer.erase(0, end + 1);
			if (decoder.invalid_frame) { error = "Invalid GPU collector frame."; shutdown(); return; }
		}
		if (buffer.size() > 8192) { error = "Invalid GPU collector frame."; shutdown(); return; }
	}
	for (int n = 0; n < 16; ++n) {
		ssize_t count = read(error_fd, bytes, sizeof bytes);
		if (count <= 0) break;
		stderr_text.append(bytes, size_t(count));
		if (stderr_text.size() > 2048) stderr_text.erase(0, stderr_text.size() - 2048);
	}
	int status = 0;
	if (waitpid(child, &status, WNOHANG) == child) {
		child = -1;
		error = fmt::format("GPU collector exited ({}): {}",
			WIFSIGNALED(status) ? fmt::format("signal {}, {}", WTERMSIG(status), strsignal(WTERMSIG(status)))
				: fmt::format("status {}", WEXITSTATUS(status)),
			stderr_text.empty() ? "no error output" : safe_text(stderr_text));
		Logger::warning("{}", error);
		shutdown();
	}
#endif
}

std::string draw(bool redraw) {
	using namespace Tools;
	poll();
	Input::mouse_mappings.clear();
	const int width = Term::width, height = Term::height;
	std::vector<ScreenRow> rows(std::max(0, height));
	auto finish = [&]() {
		// Erasing the entire screen before each sample makes xterm flash.
		// Repaint changed rows in place and erase any obsolete tails.
		const bool full = redraw or width != previous_width or rows.size() != previous_rows.size();
		std::string out = full ? Term::clear : "";
		for (size_t i = 0; i < rows.size(); ++i) {
			const auto& row = rows[i];
			if (full ? row.text.empty() : row.text == previous_rows[i].text) continue;
			out += Mv::to(int(i) + 1, 1) + row.text;
			if (not full and previous_rows[i].columns > row.columns)
				out += Fx::e + "K"; // Also remove glyph overhang at the former right edge.
		}
		previous_rows = std::move(rows);
		previous_width = width;
		if (not out.empty()) out += Fx::reset;
		return out;
	};
	auto line = [&](int row, int col, const std::string& text, const std::string& color = "main_fg", int limit = -1) {
		if (row < 1 or row > height or col < 1 or col > width) return;
		int available = width - col + 1;
		if (limit >= 0) available = std::min(available, limit);
		auto clipped = uresize(text, size_t(available));
		rows[row - 1].append(col, Theme::c(color) + clipped, int(ulen(clipped)));
	};
	if (width < 20 or height < 12) {
		line(1, 1, "Enlarge terminal. Esc Back.");
		return finish();
	}
	auto hints = [&](int row, std::string_view text, const std::string& color = "main_fg") {
		// Clip the ASCII labels before adding terminal color sequences.
		const auto visible = text.substr(0, width - 1);
		rows[row - 1].append(2, Draw::shortcut_hints(visible, color), int(visible.size()));
	};
	auto status_page = [&](const std::string& status) {
		auto lines = wrap_text(status, size_t(width - 2));
		const int per_page = height - 10;
		const int pages = std::max(1, (int(lines.size()) + per_page - 1) / per_page);
		page = std::clamp(page, 0, pages - 1);
		for (int i = 0; i < per_page and page * per_page + i < int(lines.size()); ++i)
			line(8 + i, 2, lines[page * per_page + i], "inactive_fg");
		if (pages > 1) line(height - 2, 2, fmt::format("Status {}/{} | Left/Right Page", page + 1, pages), "hi_fg");
	};
	line(1, 2, "GPU detail / GPUTaskman 0.9.0", "title");
	hints(2, "Tab GPU | c Charts | i Device | p Processes | <- -> Page | r Retry | Esc Back");
	if (not error.empty()) {
		line(4, 2, error, "title");
		line(6, 2, "Press r to retry. Check the error above. No automatic sudo.");
		return finish();
	}
	const auto age = std::chrono::duration_cast<std::chrono::seconds>(std::chrono::steady_clock::now() - last_sample).count();
	if (age > response_limit(decoder.has_frame, sample_interval)) {
		line(4, 2, "Collector is not responding. Old readings are hidden; press r to retry.", "title");
		return finish();
	}
	if (decoder.devices.empty()) {
		line(4, 2, decoder.has_frame ? "Keine GPU fuer Messwerte erkannt." : "Reading GPU inventory...", "title");
		if (decoder.has_frame)
			line(6, 2, "Keine GPU vorhanden oder GPU / Treiber nicht unterstuetzt.");
		status_page(decoder.status);
		return finish();
	}
	if (selected.empty()) selected = decoder.devices.begin()->first;
	auto it = decoder.devices.find(selected);
	if (it == decoder.devices.end()) {
		line(4, 2, selected == "select"
			? "PCI address unavailable. Press Tab to select a detected GPU."
			: "Selected GPU is not detected by the collector. Tab selects a detected GPU.", "title");
		status_page(decoder.status);
		return finish();
	}
	const auto& device = it->second;
	line(4, 2, device.name + "  [" + device.id + "]  " + (device.present ? device.source : "OFFLINE"), "title");
	const int selected_index = int(std::distance(decoder.devices.begin(), it));
	const int slots = std::max(1, (width - 15) / 20);
	const int first = (selected_index / slots) * slots;
	line(3, 2, fmt::format("GPU {}/{}", selected_index + 1, decoder.devices.size()), "main_fg", 12);
	int device_col = 15, index = 0;
	for (const auto& [id, entry] : decoder.devices) {
		if (index++ < first) continue;
		if (index > first + slots or device_col >= width) break;
		std::string label = "[" + id + (entry.present ? "]" : " offline]");
		label = uresize(label, std::min(19, width - device_col));
		line(3, device_col, label, id == selected ? "hi_fg" : "main_fg");
		Input::mouse_mappings["detail_device:" + id] = {3, device_col, 1, int(ulen(label))};
		device_col += 20;
	}
	bool permission = device.info.contains("permission_note");
	for (const auto& [_, metric] : device.metrics)
		permission = permission or metric.reason == "permission";
	line(5, 2, permission
		? "Hinweis: Einzelne Werte erfordern erhoehte Rechte (sudo)."
		: "Read-only | n/a = unknown | No automatic sudo",
		permission ? "title" : "inactive_fg");
	std::vector<std::string> status_lines;
	auto add_status = [&](const std::string& prefix, const std::string& status) {
		if (status.empty()) return;
		auto wrapped = wrap_text(prefix + status, size_t(width - 2));
		status_lines.insert(status_lines.end(), wrapped.begin(), wrapped.end());
	};
	add_status("GPU: ", device.status);
	add_status("Collector: ", decoder.status);
	const int status_limit = std::min(4, std::max(1, height - 14));
	const bool more_status = int(status_lines.size()) > status_limit;
	const int visible_status = more_status ? status_limit - 1 : int(status_lines.size());
	for (int i = 0; i < visible_status; ++i) line(6 + i, 2, status_lines[i], "inactive_fg");
	if (more_status) line(6 + visible_status, 2, "Status: i Device", "hi_fg");
	const int section_row = 6 + std::max(1, visible_status + int(more_status));
	constexpr std::string_view navigation = "Esc Back | Tab Next GPU | ";
	hints(height, navigation, "inactive_fg");
	line(height, 2 + int(navigation.size()), fmt::format("Braille history: {}, up to {} samples", sample_rate(sample_interval), history_limit), "inactive_fg");
	if (not device.present) {
		line(section_row + 1, 2, "GPU disconnected. History is retained; no current readings.", "title");
		return finish();
	}
	if (mode == 0) {
		const int graph_width = std::min(width - 15, max_graph_width);
		auto layout = chart_layout(height - 1 - section_row, int(metric_keys.size()), page);
		if (layout.per_page == 0) {
			line(section_row, 2, "Enlarge terminal for charts.", "title");
			return finish();
		}
		page = layout.page;
		const bool client_memory = device.info.contains("memory_note")
			and device.info.at("memory_note").starts_with("Visible DRM client sum");
		line(section_row, 2, fmt::format("Charts {}/{} | {}", page + 1, layout.pages, client_memory
			? "Memory: visible client sum; capacity may be estimated, not device-wide VRAM."
			: "GPU memory: % when capacity known, MiB otherwise"), "hi_fg");
		static const std::array<std::string, 9> gradients{
			"cpu", "used", "temp", "available", "upload", "free", "cached", "download", "upload"};
		int row = section_row + 1;
		for (int i = 0; i < int(layout.graph_heights.size()); ++i) {
			const int graph_height = layout.graph_heights[i];
			const int index = page * layout.per_page + i;
			const auto& metric = device.metrics.at(metric_keys[index]);
			std::string title = metric_names[index];
			if (metric_keys[index] == "temp" and device.info.contains("temp_kind") and not device.info.at("temp_kind").empty())
				title += " (" + device.info.at("temp_kind") + ")";
			title += metric.value ? fmt::format("  {:.1f} {}", *metric.value, metric.unit)
				: metric.reason == "permission" ? "  n/a - fehlende Berechtigung" : "  n/a - unavailable";
			line(row, 2, title, "title");
			double maximum = metric.unit == "%" ? 100.0 : metric.unit == "C" ? 120.0 : 1.0;
			bool has_readings = false;
			for (auto value : metric.history) has_readings = has_readings or value.has_value();
			for (auto value : metric.history)
				if (value and (*value > maximum or (metric.unit != "%" and metric.unit != "C")))
					maximum = std::max(maximum, *value * 1.1);
			const int graph_col = 13;
			line(row + 1, 2, has_readings ? fmt::format("{:>9.4g} ", maximum) : "        - ", "inactive_fg");
			line(row + 2 + graph_height / 2, 2, has_readings ? fmt::format("{:>9.4g} ", maximum / 2) : "        - ", "inactive_fg");
			line(row + graph_height + 2, 2, has_readings ? "        0 " : "        - ", "inactive_fg");
			line(row + 1, graph_col - 1, "┼" + std::string(graph_width, '-') + "┤", "inactive_fg");
			for (int y = 0; y < graph_height; ++y)
				line(row + 2 + y, graph_col - 1, y == graph_height / 2 ? "┼" : "│", "inactive_fg");
			line(row + graph_height + 2, graph_col - 1, "┼" + std::string(graph_width, '-') + "┤", "inactive_fg");
			auto graph = braille(metric.history, graph_width, graph_height, maximum);
			for (int y = 0; y < graph_height; ++y) {
				std::string plot = Theme::c("inactive_fg");
				bool trace_color = false;
				const auto& graph_color = Theme::g(gradients[index]).at(100 - y * 100 / graph_height);
				for (int x = 0; x < graph_width; ++x) {
					const auto cell = graph[y].substr(size_t(x) * 3, 3);
					const bool has_trace = cell != utf8_braille(0);
					if (has_trace != trace_color) {
						plot += has_trace ? graph_color : Theme::c("inactive_fg");
						trace_color = has_trace;
					}
					plot += has_trace ? cell : (y == graph_height / 2 ? (x % 20 == 0 ? "+" : "·")
						: (x % 20 == 0 ? "┊" : " "));
				}
				rows[row + 1 + y].append(graph_col, plot, graph_width);
			}
			line(row + graph_height + 3, graph_col, fmt::format("-{} samples", std::max<size_t>(1, std::min(metric.history.size(), size_t(graph_width * 2))) - 1), "inactive_fg", graph_width - 3);
			line(row + graph_height + 3, graph_col + graph_width - 3, "now", "inactive_fg");
			row += graph_height + 4;
		}
	} else {
		std::vector<std::string> lines;
		auto append_wrapped = [&](const std::string& text) {
			auto wrapped = wrap_text(text, size_t(width - 2));
			lines.insert(lines.end(), wrapped.begin(), wrapped.end());
		};
		if (mode == 1) {
			append_wrapped("Device / counter provenance (n/a means not supplied by the backend)");
			if (not device.status.empty()) append_wrapped("GPU status: " + device.status);
			if (not decoder.status.empty()) append_wrapped("Collector status: " + decoder.status);
			for (const auto& [key, value] : device.info) append_wrapped(key + ": " + value);
		} else {
			lines.push_back("PID       Process                   Measured VRAM MiB / engines");
			lines.push_back("Not a complete device-memory total. Uninspectable processes remain unknown.");
			for (const auto& process : device.processes) {
				auto memory = numeric(process.memory);
				lines.push_back(fmt::format("{:<9} {:<25} {}  {}", process.pid,
					process.name.substr(0, 24), memory ? fmt::format("{:.1f}", *memory / 1048576) : "n/a", process.engines));
			}
			if (device.processes.empty()) lines.push_back("No readable GPU processes reported.");
		}
		int per_page = std::max(1, height - section_row - 2), pages = std::max(1, (int(lines.size()) + per_page - 1) / per_page);
		page = std::clamp(page, 0, pages - 1);
		line(section_row, 2, fmt::format("Page {}/{}", page + 1, pages), "hi_fg");
		for (int i = 0; i < per_page and page * per_page + i < int(lines.size()); ++i)
			line(section_row + 1 + i, 2, lines[page * per_page + i]);
	}
	return finish();
}
}
