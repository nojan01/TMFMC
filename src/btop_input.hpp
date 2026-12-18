/* Copyright 2021 Aristocratos (jakob@qvantnet.com)

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

	   http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.

indent = tab
tab-size = 4
*/

#pragma once

#include <array>
#include <atomic>
#include <deque>
#include <mutex>
#include <signal.h>
#include <string>
#include <string_view>
#include <unordered_map>

using std::array;
using std::atomic;
using std::deque;
using std::string;

/* The input functions rely on the following termios parameters being set:
	Non-canonical mode (c_lflags & ~(ICANON))
	VMIN and VTIME (c_cc) set to 0
	These will automatically be set when running Term::init() from btop_tools.cpp
*/

//* Functions and variables for handling keyboard and mouse input
namespace Input {

	struct Mouse_loc {
		int line, col, height, width;
		string action{}; // Multiple hit boxes can dispatch the same action.
	};

	using MouseMap = std::unordered_map<string, Mouse_loc>;
	// Only the renderer writes the staging map.
	// Clicks only consult the last complete frame, never the map being rebuilt.
	extern MouseMap mouse_mappings;

	inline string hit_test(const MouseMap& map, int col, int line) {
		for (const auto& [key, pos] : map)
			if (col >= pos.col and col < pos.col + pos.width and line >= pos.line and line < pos.line + pos.height)
				return pos.action.empty() ? key : pos.action;
		return {};
	}

	class MouseSnapshot {
		std::mutex mutex;
		MouseMap displayed;
	public:
		void publish(const MouseMap& frame) {
			std::lock_guard lock(mutex);
			displayed = frame;
		}
		string lookup(int col, int line) {
			std::lock_guard lock(mutex);
			return hit_test(displayed, col, line);
		}
	};
	extern MouseSnapshot displayed_mouse;

	inline void clear_cpu_gpu_labels(MouseMap& map) {
		std::erase_if(map, [](const auto& entry) { return entry.first.starts_with("cpu_gpu:"); });
	}

	//* Signal mask used during polling read
	extern sigset_t signal_mask;

	extern atomic<bool> polling;

	//* Mouse column and line position
	extern array<int, 2> mouse_pos;

	//* Last entered key
	extern deque<string> history;

	//* Poll keyboard & mouse input for <timeout> ms and return input availability as a bool
	bool poll(const uint64_t timeout=0);

	//* Get a key or mouse action from input
	string get();

	//* Wait until input is available and return key
	string wait();

	//* Interrupt poll/wait
	void interrupt();

	//* Clears last entered key
	void clear();

	//* Process actions for input <key>
	void process(const std::string_view key);

}
