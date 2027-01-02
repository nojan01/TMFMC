# SPDX-License-Identifier: Apache-2.0

include(FetchContent)
FetchContent_Declare(
  googletest
  GIT_REPOSITORY https://github.com/google/googletest.git
  GIT_TAG v1.17.0
  FIND_PACKAGE_ARGS NAMES GTest
)
FetchContent_MakeAvailable(googletest)

add_library(libbtop_test)
target_include_directories(libbtop_test PUBLIC ${PROJECT_SOURCE_DIR}/src)
target_link_libraries(libbtop_test libbtop GTest::gtest_main)

add_executable(btop_test cpu_names.cpp tools.cpp mouse.cpp)
target_link_libraries(btop_test libbtop_test)

include(GoogleTest)
gtest_discover_tests(btop_test)

add_executable(gpu_detail_test gpu_detail_test.cpp)
add_test(NAME gpu_detail COMMAND gpu_detail_test)
find_package(Python3 3.11 COMPONENTS Interpreter)
if(Python3_FOUND)
  add_test(NAME gpu_collector COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/gpu_collector_test.py)
endif()

if(LINUX AND BTOP_GPU)
  # Simulated libnvidia-ml.so.1, found through LD_LIBRARY_PATH by the tests below
  enable_language(C)
  add_library(fake_nvml SHARED fake_nvml.c)
  target_link_libraries(fake_nvml PRIVATE ${CMAKE_DL_LIBS})
  set_target_properties(fake_nvml PROPERTIES PREFIX "" OUTPUT_NAME libnvidia-ml SUFFIX .so.1
    LIBRARY_OUTPUT_DIRECTORY ${CMAKE_CURRENT_BINARY_DIR}/fake_nvml)

  add_executable(gpu_history_test gpu_history_test.cpp)
  target_link_libraries(gpu_history_test libbtop_test)
  add_dependencies(gpu_history_test fake_nvml)
  add_test(NAME gpu_history COMMAND gpu_history_test ${CMAKE_CURRENT_BINARY_DIR}/gpu_history_control)
  set_tests_properties(gpu_history PROPERTIES TIMEOUT 60
    ENVIRONMENT "LD_LIBRARY_PATH=${CMAKE_CURRENT_BINARY_DIR}/fake_nvml")

  if(Python3_FOUND AND EXISTS "/usr/bin/python3")
    add_test(NAME gpu_terminal COMMAND ${Python3_EXECUTABLE}
      ${CMAKE_CURRENT_SOURCE_DIR}/gpu_terminal_test.py $<TARGET_FILE:btop> $<TARGET_FILE:fake_nvml>)
    set_tests_properties(gpu_terminal PROPERTIES TIMEOUT 25)
    add_test(NAME gpu_dashboard COMMAND ${Python3_EXECUTABLE}
      ${CMAKE_CURRENT_SOURCE_DIR}/gpu_dashboard_test.py $<TARGET_FILE:btop> $<TARGET_FILE:fake_nvml>)
    set_tests_properties(gpu_dashboard PROPERTIES TIMEOUT 120)
  endif()
endif()
