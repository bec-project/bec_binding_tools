cmake_minimum_required(VERSION 3.22)
project(bbt_example LANGUAGES CXX)

include(PySideBinding)  # from bec-binding-tools, a build requirement
find_package(Qt6 REQUIRED COMPONENTS Core)

# The library being wrapped, built here and shipped in the wheel next to the module.
set(CMAKE_AUTOMOC ON)
add_library(greeter SHARED src/greeter.cpp src/greeter.h)
target_include_directories(greeter PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}/src")
target_link_libraries(greeter PUBLIC Qt6::Core)
set_target_properties(greeter PROPERTIES CXX_STANDARD 17 VERSION 1.0.0 SOVERSION 1)

# No WRAPPERS: the headers exist at configure time, so shiboken lists the wrappers itself.
pyside_add_binding(bbt_example_native
    PACKAGE       bbt_example.Native
    HEADER        src/bindings.h
    TYPESYSTEM    src/typesystem.xml
    QT_MODULES    Core
    LINK          greeter
    BUNDLE        greeter
    DEPENDS       src/greeter.h
    POST_GENERATE dedupe_inherited_overloads
    STUBS)

install(FILES src/__init__.py DESTINATION bbt_example)
