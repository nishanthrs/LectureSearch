cmake_minimum_required(VERSION 3.16)
project(lecture_search_backend LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

find_package(Drogon CONFIG REQUIRED)

add_executable(lecture_search_backend src/main.cc)
target_compile_options(lecture_search_backend PRIVATE -Wall -Wextra)
target_link_libraries(lecture_search_backend PRIVATE Drogon::Drogon)
