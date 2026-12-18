// SPDX-License-Identifier: Apache-2.0
#include "btop_input.hpp"
#include <gtest/gtest.h>
#include <thread>

TEST(mouse, gpu_page_replaces_only_summary_labels) {
	Input::MouseSnapshot snapshot;
	Input::MouseMap map{
		{"cpu_gpu:0", {3, 5, 1, 5, "gpu_detail:a"}},
		{"cpu_gpu:1", {4, 5, 1, 5, "gpu_detail:b"}},
		{"panel_gpu:0", {8, 5, 1, 5, "gpu_detail:a"}},
		{"m", {1, 1, 1, 4}}
	};
	snapshot.publish(map);
	Input::clear_cpu_gpu_labels(map);
	map["cpu_gpu:2"] = {3, 5, 1, 5, "gpu_detail:c"};
	EXPECT_EQ(snapshot.lookup(5, 3), "gpu_detail:a");
	snapshot.publish(map);
	EXPECT_EQ(snapshot.lookup(5, 3), "gpu_detail:c");
	EXPECT_TRUE(snapshot.lookup(5, 4).empty());
	EXPECT_EQ(snapshot.lookup(5, 8), "gpu_detail:a");
	EXPECT_EQ(snapshot.lookup(2, 1), "m");
}

TEST(mouse, concurrent_refresh_and_hit_test) {
	Input::MouseSnapshot snapshot;
	Input::MouseMap map{{"first", {3, 1, 1, 5}}};
	snapshot.publish(map);
	std::jthread renderer([&] {
		for (int i = 0; i < 5000; ++i) {
			map.clear();
			map[i % 2 ? "first" : "second"] = {3, 1, 1, 5};
			snapshot.publish(map);
		}
	});
	for (int i = 0; i < 5000; ++i) {
		const auto key = snapshot.lookup(1, 3);
		ASSERT_TRUE(key == "first" or key == "second");
	}
}
