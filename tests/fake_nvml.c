// SPDX-License-Identifier: Apache-2.0
// Simulated libnvidia-ml.so.1 for tests without NVIDIA hardware. Every call reads the
// control file named by FAKE_NVML, with lines such as "gpus=8" or "lost=1":
//   gpus     number of GPUs (default 2)       lost     bit mask of GPUs that are lost
//   delay    block GPU 0 for N milliseconds   pcie     duration of one PCIe query in ms
//   invalid  1: return placeholder values     total0   1: total memory is 0
//   over     1: more memory used than present
//   reset    1: a lost GPU only returns after the NVML session was restarted
//   absent   bit mask of GPUs without a device handle
#define _GNU_SOURCE
#include <dlfcn.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

enum { OK = 0, INVALID_ARGUMENT = 2, NOT_SUPPORTED = 3, GPU_IS_LOST = 15 };
typedef unsigned int uint;

static uint setting(const char* name, uint value) {
	const char* path = getenv("FAKE_NVML");
	FILE* file = path ? fopen(path, "r") : NULL;
	char line[64];
	const size_t length = strlen(name);
	while (file && fgets(line, sizeof line, file))
		if (!strncmp(line, name, length) && line[length] == '=') value = strtoul(line + length + 1, NULL, 0);
	if (file) fclose(file);
	return value;
}

static uint was_lost;
static int sessions;

static uint number(void* device) { return (uint)(uintptr_t)device - 1; }

static int state(void* device) {
	if (number(device) == 0) usleep(setting("delay", 0) * 1000);
	if (!device) return INVALID_ARGUMENT;
	if (setting("lost", 0) >> number(device) & 1) {
		was_lost |= 1u << number(device);
		return GPU_IS_LOST;
	}
	return setting("reset", 0) && was_lost >> number(device) & 1 ? GPU_IS_LOST : OK;
}

static int reading(void* device, uint* out, uint value) {
	const int result = state(device);
	if (result == OK) *out = setting("invalid", 0) ? UINT32_MAX : value;
	return result;
}

const char* nvmlErrorString(int result) { return result == GPU_IS_LOST ? "GPU is lost" : "simulated error"; }
int nvmlInit_v2(void) { ++sessions; return OK; }
int nvmlInit(void) { return setting("lost", 0) ? GPU_IS_LOST : nvmlInit_v2(); }
int nvmlInitWithFlags(uint flags) { (void)flags; return nvmlInit_v2(); }
int nvmlShutdown(void) { if (--sessions == 0) was_lost = 0; return OK; }
int nvmlDeviceGetCount(uint* count) { *count = setting("gpus", 2); return OK; }
int nvmlDeviceGetCount_v2(uint* count) { return nvmlDeviceGetCount(count); }
int nvmlDeviceGetHandleByIndex(uint index, void** device) { if (setting("absent", 0) >> index & 1) return GPU_IS_LOST; *device = (void*)(uintptr_t)(index + 1); return OK; }
int nvmlDeviceGetHandleByIndex_v2(uint index, void** device) { return nvmlDeviceGetHandleByIndex(index, device); }
int nvmlDeviceGetHandleByPciBusId_v2(const char* address, void** device) {
	uint domain, bus;
	if (sscanf(address, "%x:%x:", &domain, &bus) != 2 || bus < 1 || bus > setting("gpus", 2)) return INVALID_ARGUMENT;
	*device = (void*)(uintptr_t)bus;
	return state(*device);
}
int nvmlDeviceGetName(void* device, char* name, uint length) { snprintf(name, length, "FakeGPU%u", number(device)); return OK; }
int nvmlDeviceGetPowerManagementLimit(void* device, uint* limit) { (void)device; *limit = 400000; return OK; }
int nvmlDeviceGetTemperatureThreshold(void* device, int type, uint* limit) { (void)device; (void)type; *limit = 90; return OK; }
int nvmlDeviceGetPowerState(void* device, int* value) { *value = 0; return state(device); }
int nvmlDeviceGetClockInfo(void* device, int type, uint* value) { (void)type; return reading(device, value, 1500); }
int nvmlDeviceGetPowerUsage(void* device, uint* value) { return reading(device, value, 321000); }
int nvmlDeviceGetTemperature(void* device, int type, uint* value) { (void)type; return reading(device, value, 62); }

int nvmlDeviceGetUtilizationRates(void* device, uint* value) {
	value[1] = setting("invalid", 0) ? UINT32_MAX : 27;
	return reading(device, value, 51 + number(device));
}

int nvmlDeviceGetEncoderUtilization(void* device, uint* value, uint* period) { *period = 0; return reading(device, value, 11); }
int nvmlDeviceGetDecoderUtilization(void* device, uint* value, uint* period) { *period = 0; return reading(device, value, 12); }

int nvmlDeviceGetPcieThroughput(void* device, int counter, uint* value) {
	(void)counter;
	usleep(setting("pcie", 0) * 1000);
	return reading(device, value, 1000);
}

int nvmlDeviceGetMemoryInfo(void* device, unsigned long long* memory) {
	memory[0] = setting("total0", 0) ? 0 : 80ULL << 30;
	memory[2] = setting("over", 0) ? 90ULL << 30 : 40ULL << 30;
	memory[1] = memory[0] > memory[2] ? memory[0] - memory[2] : 0;
	return state(device);
}

int nvmlDeviceGetPciInfo_v3(void* device, void* out) {
	struct { char legacy[16]; uint domain, bus, slot, id, subsystem; char bus_id[32]; }* pci = out;
	memset(pci, 0, sizeof *pci);
	pci->bus = number(device) + 1;
	snprintf(pci->bus_id, sizeof pci->bus_id, "00000000:%02X:00.0", pci->bus);
	return OK;
}

// When preloaded: a process blocked in a driver call does not end, not even after SIGKILL.
int kill(pid_t pid, int signal) {
	if (getenv("FAKE_BLOCKED_PROCESS") && (signal == SIGTERM || signal == SIGKILL)) return 0;
	int (*real)(pid_t, int) = (int (*)(pid_t, int))dlsym(RTLD_NEXT, "kill");
	return real(pid, signal);
}
