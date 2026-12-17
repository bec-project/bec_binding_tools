# PySideBinding.cmake: pyside_add_binding() builds a Shiboken6 binding module for a PySide6 wheel.
#
# Part of bec_binding_tools. A binding lists `bec-binding-tools` in build-system.requires;
# scikit-build-core then puts this directory on CMAKE_MODULE_PATH:
#
#   include(PySideBinding)
#   find_package(Qt6 REQUIRED COMPONENTS Core Gui Widgets)
#   pyside_add_binding(<target> PACKAGE ... HEADER ... TYPESYSTEM ... QT_MODULES ...)
#
# Shiboken, libshiboken and libpyside come from the CMake packages inside the PySide6,
# shiboken6 and shiboken6-generator wheels (6.10 or newer) of the interpreter that runs the
# build. The Qt kit (C++ headers and CMake files) comes from CMAKE_PREFIX_PATH and must match
# the PySide6 version. At run time the module loads the Qt libraries of the PySide6 wheel,
# never the kit's: every RPATH points into the installed wheels.

include_guard(GLOBAL)

if(CMAKE_VERSION VERSION_LESS 3.22)
    message(FATAL_ERROR "PySideBinding.cmake needs CMake 3.22 or newer, found ${CMAKE_VERSION}")
endif()

# The package directory: generate.py, stubs.py and fixups/ sit next to cmake/.
get_filename_component(PYSIDE_BINDING_KIT_DIR "${CMAKE_CURRENT_LIST_DIR}" DIRECTORY)
file(STRINGS "${PYSIDE_BINDING_KIT_DIR}/__init__.py" _pyside_kit_line
    REGEX "^__version__ = " LIMIT_COUNT 1)
string(REGEX REPLACE "^__version__ = \"([^\"]+)\".*" "\\1" PYSIDE_BINDING_KIT_VERSION
    "${_pyside_kit_line}")

# OpenGL on Linux: Qt6::Gui's link interface names OpenGL::GL. CMake's default (GLVND) makes that
# libOpenGL.so.0 and libGLX.so.0, which are not manylinux system libraries and are missing on
# many systems (libOpenGL is a separate package on Debian and Ubuntu); with LEGACY it is
# libGL.so.1, which PySide6's own Qt6Gui needs anyway. --as-needed then links only the libraries
# a binary uses. Sub-builds get both through pyside_binding_subbuild_cache().
if(UNIX AND NOT APPLE)
    if(NOT DEFINED OpenGL_GL_PREFERENCE)
        set(OpenGL_GL_PREFERENCE LEGACY)
    endif()
    foreach(_pyside_kind EXE SHARED MODULE)
        if(NOT CMAKE_${_pyside_kind}_LINKER_FLAGS MATCHES "--as-needed")
            string(PREPEND CMAKE_${_pyside_kind}_LINKER_FLAGS "-Wl,--as-needed ")
        endif()
    endforeach()
endif()

# How closely the Qt kit must match the PySide6 version:
# patch: the kit has the PySide6 version (needed for private Qt API such as QRhi).
# minor: the kit is of the same minor series (enough for public Qt API, which Qt keeps binary
# compatible across patch releases).
# The package.pin of bindings.toml decides, so every build frontend agrees; -DPYSIDE_KIT_MATCH
# overrides it.
if(NOT DEFINED PYSIDE_KIT_MATCH)
    set(PYSIDE_KIT_MATCH patch)
    if(EXISTS "${CMAKE_SOURCE_DIR}/bindings.toml")
        file(STRINGS "${CMAKE_SOURCE_DIR}/bindings.toml" _pyside_pin
            REGEX "^pin[ \t]*=" LIMIT_COUNT 1)
        if(_pyside_pin MATCHES "\"(minor|patch)\"")
            set(PYSIDE_KIT_MATCH "${CMAKE_MATCH_1}")
        endif()
    endif()
endif()

find_package(Python 3.10 REQUIRED COMPONENTS Interpreter Development.Module)

# Ask the interpreter that runs the build where the wheels are. Under build isolation a python3
# from PATH is another interpreter with other (or no) PySide6.
execute_process(
    COMMAND "${Python_EXECUTABLE}" "${PYSIDE_BINDING_KIT_DIR}/generate.py" locate
    OUTPUT_VARIABLE _pyside_locate
    ERROR_VARIABLE _pyside_locate_error
    RESULT_VARIABLE _pyside_locate_rc
    OUTPUT_STRIP_TRAILING_WHITESPACE)
if(NOT _pyside_locate_rc EQUAL 0)
    message(FATAL_ERROR "PySideBinding: ${_pyside_locate_error}")
endif()
string(JSON PYSIDE_VERSION GET "${_pyside_locate}" version)
string(JSON PYSIDE_PACKAGE_DIR GET "${_pyside_locate}" pyside_dir)
string(JSON SHIBOKEN_PACKAGE_DIR GET "${_pyside_locate}" shiboken_dir)
string(JSON SHIBOKEN_GENERATOR_PACKAGE_DIR GET "${_pyside_locate}" generator_dir)

# Qt's own config files; the wheels' locations win over anything cached from an earlier run.
set(Shiboken6_DIR "${SHIBOKEN_PACKAGE_DIR}/lib/cmake/Shiboken6")
set(PySide6_DIR "${PYSIDE_PACKAGE_DIR}/lib/cmake/PySide6")
set(Shiboken6Tools_DIR "${SHIBOKEN_GENERATOR_PACKAGE_DIR}/lib/cmake/Shiboken6Tools")
set(SHIBOKEN6TOOLS_SKIP_FIND_DEPENDENCIES ON)
find_package(Shiboken6 "${PYSIDE_VERSION}" EXACT REQUIRED)
find_package(PySide6 "${PYSIDE_VERSION}" EXACT REQUIRED)
find_package(Shiboken6Tools "${PYSIDE_VERSION}" EXACT REQUIRED)

foreach(_config RELEASE RELWITHDEBINFO MINSIZEREL DEBUG NOCONFIG)
    get_target_property(SHIBOKEN6_EXECUTABLE Shiboken6::shiboken6 IMPORTED_LOCATION_${_config})
    if(SHIBOKEN6_EXECUTABLE)
        break()
    endif()
endforeach()
if(NOT SHIBOKEN6_EXECUTABLE)
    message(FATAL_ERROR "PySideBinding: Shiboken6::shiboken6 has no imported location")
endif()
# 6.12 moved the wheel headers (include/PySide6/..., include/shiboken6/...); the targets follow.
get_target_property(PYSIDE_INCLUDE_DIR PySide6::pyside6 INTERFACE_INCLUDE_DIRECTORIES)
message(STATUS "PySideBinding ${PYSIDE_BINDING_KIT_VERSION}: PySide6 ${PYSIDE_VERSION} in "
    "${PYSIDE_PACKAGE_DIR}, Qt kit must match to the ${PYSIDE_KIT_MATCH}")

# Writes <out> as a JSON string literal of <value>.
function(_pyside_json_string out value)
    string(REPLACE "\\" "\\\\" value "${value}")
    string(REPLACE "\"" "\\\"" value "${value}")
    set(${out} "\"${value}\"" PARENT_SCOPE)
endfunction()

# Writes <out> as a JSON array of the remaining arguments.
function(_pyside_json_array out)
    set(items)
    foreach(item IN LISTS ARGN)
        _pyside_json_string(quoted "${item}")
        list(APPEND items "${quoted}")
    endforeach()
    list(JOIN items ", " joined)
    set(${out} "[${joined}]" PARENT_SCOPE)
endfunction()

# Include directories of <target> usable at configure time: $<BUILD_INTERFACE:...> unwrapped,
# $<INSTALL_INTERFACE:...> dropped.
function(_pyside_target_include_dirs out target)
    set(result)
    get_target_property(dirs ${target} INTERFACE_INCLUDE_DIRECTORIES)
    if(dirs)
        foreach(dir IN LISTS dirs)
            if(dir MATCHES "^\\$<BUILD_INTERFACE:(.*)>$")
                list(APPEND result "${CMAKE_MATCH_1}")
            elseif(dir MATCHES "^\\$<INSTALL_INTERFACE:")
            elseif(dir MATCHES "\\$<")
                message(WARNING "pyside_add_binding: ${target} include directory ${dir} is a "
                    "generator expression; pass it in INCLUDE_DIRS instead")
            else()
                list(APPEND result "${dir}")
            endif()
        endforeach()
    endif()
    set(${out} "${result}" PARENT_SCOPE)
endfunction()

# RPATH of a library installed <depth> directories below site-packages: its own directory,
# then the PySide6 wheel's Qt and the libpyside / libshiboken directories.
function(_pyside_wheel_rpath out depth)
    if(APPLE)
        set(origin "@loader_path")
    else()
        set(origin "$ORIGIN")
    endif()
    set(up "")
    if(depth GREATER 0)
        foreach(i RANGE 1 ${depth})
            string(APPEND up "../")
        endforeach()
    endif()
    set(${out}
        "${origin}"
        "${origin}/${up}PySide6/Qt/lib"
        "${origin}/${up}PySide6"
        "${origin}/${up}shiboken6"
        PARENT_SCOPE)
endfunction()

# Depth below site-packages of a wheel directory ("." is 0, "pkg" is 1, "pkg/sub" is 2).
function(_pyside_dir_depth out dir)
    if(dir STREQUAL "." OR dir STREQUAL "")
        set(${out} 0 PARENT_SCOPE)
        return()
    endif()
    string(REGEX REPLACE "/+$" "" dir "${dir}")
    string(REPLACE "/" ";" parts "${dir}")
    list(LENGTH parts depth)
    set(${out} ${depth} PARENT_SCOPE)
endfunction()

function(_pyside_check_qt_kit)
    if(NOT Qt6_VERSION)
        message(FATAL_ERROR "pyside_add_binding: call find_package(Qt6 ...) before it")
    endif()
    set(kit "${Qt6_VERSION}")
    set(wheel "${PYSIDE_VERSION}")
    if(PYSIDE_KIT_MATCH STREQUAL "minor")
        string(REGEX MATCH "^[0-9]+\\.[0-9]+" kit "${kit}")
        string(REGEX MATCH "^[0-9]+\\.[0-9]+" wheel "${wheel}")
    elseif(NOT PYSIDE_KIT_MATCH STREQUAL "patch")
        message(FATAL_ERROR "PYSIDE_KIT_MATCH must be patch or minor, not ${PYSIDE_KIT_MATCH}")
    endif()
    if(NOT kit VERSION_EQUAL wheel)
        message(FATAL_ERROR
            "The Qt kit ${Qt6_VERSION} (${Qt6_DIR}) does not match PySide6 ${PYSIDE_VERSION} "
            "(PYSIDE_KIT_MATCH=${PYSIDE_KIT_MATCH}). Put the kit of that Qt version first in "
            "CMAKE_PREFIX_PATH, e.g. with `bbt kit ${PYSIDE_VERSION}`.")
    endif()
endfunction()

# pyside_add_binding(<target>
#     PACKAGE <typesystem package: the module's import path, e.g. pkg.Native, or a bare name>
#     HEADER <global header that includes the wrapped API>
#     TYPESYSTEM <typesystem XML>
#     [QT_MODULES Core Gui Widgets ...]  Qt modules the API uses, each needs its Qt6:: target
#     [INSTALL_DIR <dir in the wheel>]   default: the parent of a dotted PACKAGE, else "."
#     [WRAPPERS <class wrapper base names, e.g. qtermwidget>]
#                                        default: shiboken runs at configure time and its output
#                                        is listed; needed when the wrapped headers only exist
#                                        after a build step (ExternalProject)
#     [INCLUDE_DIRS <dirs>]              to parse and compile the header
#     [LINK <libraries being wrapped>]   their include directories are parsed too
#     [BUNDLE <shared library targets or files>]  shipped next to the module
#     [DATA <files or directories>]      shipped next to the module
#     [DEPENDS <files>]                  regenerate when they change (the wrapped headers)
#     [POST_GENERATE <fix-ups>]          names of the kit's fixups/ or script paths; each
#                                        gets the generated package directory
#     [SHIBOKEN_OPTIONS <options>]       extra shiboken options
#     [FORCE_INCLUDE <header>]           included first in every generated source
#     [STUBS]                            write <module>.pyi at install time
#     [FULL_PYTHON_API])                 build without Py_LIMITED_API, as <module>.cpython-3XY-...so,
#                                        for glue code that needs the full Python C API; the wheel
#                                        is then per Python (abi3 = false in bindings.toml)
function(pyside_add_binding target)
    cmake_parse_arguments(PARSE_ARGV 1 arg "STUBS;FULL_PYTHON_API"
        "PACKAGE;HEADER;TYPESYSTEM;INSTALL_DIR;FORCE_INCLUDE"
        "QT_MODULES;WRAPPERS;INCLUDE_DIRS;LINK;BUNDLE;DATA;DEPENDS;POST_GENERATE;SHIBOKEN_OPTIONS")
    if(arg_UNPARSED_ARGUMENTS)
        message(FATAL_ERROR "pyside_add_binding: unknown arguments ${arg_UNPARSED_ARGUMENTS}")
    endif()
    foreach(required PACKAGE HEADER TYPESYSTEM)
        if(NOT arg_${required})
            message(FATAL_ERROR "pyside_add_binding(${target}): ${required} is required")
        endif()
    endforeach()
    _pyside_check_qt_kit()

    get_filename_component(header "${arg_HEADER}" ABSOLUTE)
    get_filename_component(typesystem "${arg_TYPESYSTEM}" ABSOLUTE)
    get_filename_component(header_dir "${header}" DIRECTORY)
    get_filename_component(typesystem_dir "${typesystem}" DIRECTORY)

    # pkg.Native: generated into <gen>/pkg/Native/, files named native_*, installed as
    # pkg/Native.abi3.so, PyInit_Native.
    string(REGEX REPLACE "^.*\\." "" module_name "${arg_PACKAGE}")
    string(TOLOWER "${module_name}" module_lower)
    string(REPLACE "." "/" package_path "${arg_PACKAGE}")
    if(DEFINED arg_INSTALL_DIR)
        set(install_dir "${arg_INSTALL_DIR}")
    elseif(arg_PACKAGE MATCHES "\\.")
        string(REGEX REPLACE "/[^/]+$" "" install_dir "${package_path}")
    else()
        set(install_dir ".")
    endif()
    _pyside_dir_depth(install_depth "${install_dir}")
    _pyside_wheel_rpath(rpath ${install_depth})

    set(binary_dir "${CMAKE_CURRENT_BINARY_DIR}/${target}_binding")
    set(output_dir "${binary_dir}/generated")
    set(package_dir "${output_dir}/${package_path}")
    set(config_file "${binary_dir}/generate.json")
    set(info_file "${binary_dir}/${module_name}.binding.json")

    # What shiboken parses: the Qt modules, our include directories, those of the wrapped
    # libraries, and the directory of the header.
    set(include_paths)
    foreach(qt_module IN LISTS arg_QT_MODULES)
        if(NOT TARGET Qt6::${qt_module})
            message(FATAL_ERROR "pyside_add_binding(${target}): Qt6::${qt_module} not found; "
                "add ${qt_module} to find_package(Qt6 COMPONENTS ...)")
        endif()
        _pyside_target_include_dirs(dirs Qt6::${qt_module})
        list(APPEND include_paths ${dirs})
    endforeach()
    foreach(dir IN LISTS arg_INCLUDE_DIRS)
        get_filename_component(dir "${dir}" ABSOLUTE)
        list(APPEND include_paths "${dir}")
    endforeach()
    foreach(lib IN LISTS arg_LINK)
        if(TARGET ${lib})
            _pyside_target_include_dirs(dirs ${lib})
            list(APPEND include_paths ${dirs})
        endif()
    endforeach()
    list(APPEND include_paths "${header_dir}")
    list(REMOVE_DUPLICATES include_paths)

    set(options
        --generator-set=shiboken
        --enable-parent-ctor-heuristic
        --enable-pyside-extensions
        --enable-return-value-heuristic
        --use-isnull-as-nb_nonzero
        --avoid-protected-hack
        # parse with the standard library headers of the compiler that builds the module
        "--compiler-path=${CMAKE_CXX_COMPILER}"
        "--compiler=${CMAKE_CXX_COMPILER_ID}")
    if(APPLE)
        # CMake 4 leaves CMAKE_OSX_SYSROOT empty; shiboken's clang still needs the SDK.
        set(sysroot "${CMAKE_OSX_SYSROOT}")
        if(NOT sysroot)
            execute_process(COMMAND xcrun --show-sdk-path
                OUTPUT_VARIABLE sysroot OUTPUT_STRIP_TRAILING_WHITESPACE)
        endif()
        list(APPEND options "--compiler-argument=-isysroot${sysroot}")
        get_target_property(qt_core_framework Qt6::Core FRAMEWORK)
        if(qt_core_framework)
            get_filename_component(qt_lib_dir "${Qt6_DIR}/../.." ABSOLUTE)
            list(APPEND options "--framework-include-paths=${qt_lib_dir}")
        endif()
    endif()
    list(APPEND options ${arg_SHIBOKEN_OPTIONS})

    set(fixups)
    set(fixup_scripts)
    foreach(fixup IN LISTS arg_POST_GENERATE)
        if(EXISTS "${PYSIDE_BINDING_KIT_DIR}/fixups/${fixup}.py")
            set(script "${PYSIDE_BINDING_KIT_DIR}/fixups/${fixup}.py")
        else()
            get_filename_component(script "${fixup}" ABSOLUTE)
            if(NOT EXISTS "${script}")
                message(FATAL_ERROR "pyside_add_binding(${target}): no fix-up ${fixup} "
                    "(neither a fix-up of the kit nor a script path)")
            endif()
        endif()
        list(APPEND fixup_scripts "${script}")
    endforeach()

    _pyside_json_array(j_options ${options})
    _pyside_json_array(j_includes ${include_paths})
    _pyside_json_array(j_typesystems "${PYSIDE_TYPESYSTEMS}" "${typesystem_dir}"
        "${CMAKE_CURRENT_SOURCE_DIR}")
    _pyside_json_array(j_fixups ${fixup_scripts})
    _pyside_json_array(j_wrappers ${arg_WRAPPERS})
    _pyside_json_array(j_modules ${arg_QT_MODULES})
    foreach(field target arg_PACKAGE module_name module_lower SHIBOKEN6_EXECUTABLE header
            typesystem output_dir package_dir info_file PYSIDE_VERSION Qt6_VERSION
            PYSIDE_KIT_MATCH PYSIDE_BINDING_KIT_VERSION CMAKE_CXX_COMPILER_ID
            CMAKE_CXX_COMPILER_VERSION)
        _pyside_json_string(j_${field} "${${field}}")
    endforeach()
    if(arg_WRAPPERS)
        set(j_listing false)
    else()
        set(j_listing true)
    endif()
    file(WRITE "${config_file}.tmp" "{
  \"target\": ${j_target},
  \"package\": ${j_arg_PACKAGE},
  \"module\": ${j_module_name},
  \"module_lower\": ${j_module_lower},
  \"shiboken\": ${j_SHIBOKEN6_EXECUTABLE},
  \"options\": ${j_options},
  \"include_paths\": ${j_includes},
  \"typesystem_paths\": ${j_typesystems},
  \"header\": ${j_header},
  \"typesystem\": ${j_typesystem},
  \"output_dir\": ${j_output_dir},
  \"package_dir\": ${j_package_dir},
  \"wrappers\": ${j_wrappers},
  \"listed_at_configure\": ${j_listing},
  \"fixups\": ${j_fixups},
  \"info_file\": ${j_info_file},
  \"qt_modules\": ${j_modules},
  \"pyside_version\": ${j_PYSIDE_VERSION},
  \"qt_kit_version\": ${j_Qt6_VERSION},
  \"kit_match\": ${j_PYSIDE_KIT_MATCH},
  \"kit_version\": ${j_PYSIDE_BINDING_KIT_VERSION},
  \"compiler\": ${j_CMAKE_CXX_COMPILER_ID},
  \"compiler_version\": ${j_CMAKE_CXX_COMPILER_VERSION}
}
")
    # Only a changed configuration regenerates the wrappers.
    file(COPY_FILE "${config_file}.tmp" "${config_file}" ONLY_IF_DIFFERENT)

    set(generator "${PYSIDE_BINDING_KIT_DIR}/generate.py")
    set(sources "${package_dir}/${module_lower}_module_wrapper.cpp")
    if(arg_WRAPPERS)
        foreach(wrapper IN LISTS arg_WRAPPERS)
            list(APPEND sources "${package_dir}/${wrapper}_wrapper.cpp")
        endforeach()
    else()
        # Let shiboken say which wrappers it writes. Its inputs become configure dependencies,
        # so a class that a header newly declares gets its wrapper compiled.
        execute_process(
            COMMAND "${Python_EXECUTABLE}" "${generator}" list "${config_file}"
            OUTPUT_VARIABLE listed
            ERROR_VARIABLE listing_error
            RESULT_VARIABLE rc
            OUTPUT_STRIP_TRAILING_WHITESPACE)
        if(NOT rc EQUAL 0)
            message(FATAL_ERROR "shiboken6 failed for ${arg_PACKAGE}:\n${listing_error}")
        endif()
        foreach(wrapper IN LISTS listed)
            list(APPEND sources "${package_dir}/${wrapper}_wrapper.cpp")
        endforeach()
        list(LENGTH listed count)
        message(STATUS "shiboken6: ${arg_PACKAGE} wraps ${count} classes")
        set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
            "${header}" "${typesystem}" ${arg_DEPENDS})
    endif()

    add_custom_command(
        OUTPUT ${sources} "${info_file}"
        COMMAND "${Python_EXECUTABLE}" "${generator}" generate "${config_file}"
        DEPENDS "${header}" "${typesystem}" "${config_file}" "${generator}" ${fixup_scripts}
                ${arg_DEPENDS}
        COMMENT "shiboken6: generating ${arg_PACKAGE}"
        VERBATIM)

    add_library(${target} MODULE ${sources})
    target_include_directories(${target} PRIVATE "${package_dir}" ${arg_INCLUDE_DIRS})
    foreach(qt_module IN LISTS arg_QT_MODULES)
        target_include_directories(${target} PRIVATE "${PYSIDE_INCLUDE_DIR}/Qt${qt_module}")
        target_link_libraries(${target} PRIVATE Qt6::${qt_module})
    endforeach()
    # libshiboken carries the Python headers and Py_LIMITED_API (3.10 in 6.11 and 6.12).
    target_link_libraries(${target} PRIVATE
        Shiboken6::libshiboken PySide6::pyside6 Python::Module ${arg_LINK})
    if(arg_FORCE_INCLUDE)
        get_filename_component(force_include "${arg_FORCE_INCLUDE}" ABSOLUTE)
        target_compile_options(${target} PRIVATE "SHELL:-include \"${force_include}\"")
    endif()
    if(arg_FULL_PYTHON_API)
        # libshiboken's targets define Py_LIMITED_API; compile options come after the definitions.
        target_compile_options(${target} PRIVATE "-UPy_LIMITED_API")
        set(module_suffix ".${Python_SOABI}.so")  # e.g. .cpython-313-x86_64-linux-gnu.so
    else()
        set(module_suffix ".abi3.so")
    endif()
    # Generated code warns a lot; shiboken's own warnings go to the binding report.
    target_compile_options(${target} PRIVATE -w)

    # Export PyInit_<module> only. abi3audit reads every exported "Py..." symbol as a use of
    # the Python API, and shiboken's converter functions are named that way.
    if(APPLE)
        target_link_options(${target} PRIVATE
            "LINKER:-exported_symbol,_PyInit_${module_name}" "LINKER:-undefined,dynamic_lookup")
    else()
        set(version_script "${binary_dir}/exports.map")
        file(WRITE "${version_script}.tmp" "{\n  global: PyInit_${module_name};\n  local: *;\n};\n")
        file(COPY_FILE "${version_script}.tmp" "${version_script}" ONLY_IF_DIFFERENT)
        target_link_options(${target} PRIVATE "LINKER:--version-script=${version_script}")
        set_property(TARGET ${target} APPEND PROPERTY LINK_DEPENDS "${version_script}")
    endif()

    # The build tree has no Qt of its own to run against: link once with the wheel's RPATH.
    set_target_properties(${target} PROPERTIES
        PREFIX ""
        OUTPUT_NAME "${module_name}"
        SUFFIX "${module_suffix}"
        BUILD_WITH_INSTALL_RPATH TRUE
        INSTALL_RPATH "${rpath}")

    install(TARGETS ${target} LIBRARY DESTINATION "${install_dir}")

    # A bundled library goes next to the module under its soname (wheels have no symlinks).
    foreach(lib IN LISTS arg_BUNDLE)
        if(TARGET ${lib})
            get_target_property(imported ${lib} IMPORTED)
            if(NOT imported)
                set_target_properties(${lib} PROPERTIES
                    BUILD_WITH_INSTALL_RPATH TRUE
                    INSTALL_RPATH "${rpath}")
                if(APPLE)
                    set_target_properties(${lib} PROPERTIES INSTALL_NAME_DIR "@rpath")
                endif()
            endif()
            install(CODE "
                file(REAL_PATH \"$<TARGET_FILE:${lib}>\" _pyside_bundled)
                file(INSTALL \"\${_pyside_bundled}\"
                    DESTINATION \"\${CMAKE_INSTALL_PREFIX}/${install_dir}\"
                    RENAME \"$<TARGET_SONAME_FILE_NAME:${lib}>\")
            ")
        else()
            install(FILES "${lib}" DESTINATION "${install_dir}")
        endif()
    endforeach()

    foreach(item IN LISTS arg_DATA)
        get_filename_component(item "${item}" ABSOLUTE)
        if(IS_DIRECTORY "${item}")
            get_filename_component(name "${item}" NAME)
            install(DIRECTORY "${item}/" DESTINATION "${install_dir}/${name}")
        else()
            install(FILES "${item}" DESTINATION "${install_dir}")
        endif()
    endforeach()

    install(FILES "${info_file}" DESTINATION "${install_dir}")

    if(arg_STUBS)
        string(REPLACE ";" "," preload "${arg_QT_MODULES}")
        install(CODE "
            execute_process(
                COMMAND \"${Python_EXECUTABLE}\" \"${PYSIDE_BINDING_KIT_DIR}/stubs.py\"
                    --package \"${arg_PACKAGE}\"
                    --dir \"\$ENV{DESTDIR}\${CMAKE_INSTALL_PREFIX}/${install_dir}\"
                    --preload \"${preload}\"
                COMMAND_ERROR_IS_FATAL ANY)
        ")
    endif()

    set_target_properties(${target} PROPERTIES
        PYSIDE_BINDING_PACKAGE "${arg_PACKAGE}"
        PYSIDE_BINDING_INSTALL_DIR "${install_dir}")
endfunction()

# Appends set(<name> "<value>" CACHE <type> "" FORCE) to _pyside_cache_content; skips empty
# values. A macro, so that a list value keeps its semicolons.
macro(_pyside_cache_entry name type value)
    set(_pyside_value "${value}")
    if(NOT _pyside_value STREQUAL "")
        string(REPLACE "\\" "\\\\" _pyside_value "${_pyside_value}")
        string(REPLACE "\"" "\\\"" _pyside_value "${_pyside_value}")
        string(APPEND _pyside_cache_content
            "set(${name} \"${_pyside_value}\" CACHE ${type} \"\" FORCE)\n")
    endif()
endmacro()

# Writes an initial cache for a sub-build (ExternalProject) of a library that the binding
# bundles: same compilers, build type, Qt kit, linker flags and macOS settings, libraries in
# lib/, and the RPATH the library needs next to the module in the wheel.
#
#   pyside_binding_subbuild_cache(<out_var> [INSTALL_DIR <wheel dir of the module>]
#                                 [PREFIX_PATH <more prefixes>...])
#   ExternalProject_Add(... CMAKE_ARGS -C ${<out_var>} -DCMAKE_INSTALL_PREFIX=...)
function(pyside_binding_subbuild_cache out)
    cmake_parse_arguments(PARSE_ARGV 1 arg "" "INSTALL_DIR" "PREFIX_PATH")
    if(NOT DEFINED arg_INSTALL_DIR)
        set(arg_INSTALL_DIR ".")
    endif()
    _pyside_dir_depth(depth "${arg_INSTALL_DIR}")
    _pyside_wheel_rpath(rpath ${depth})
    set(prefix_path ${arg_PREFIX_PATH} ${CMAKE_PREFIX_PATH})
    if(DEFINED ENV{CMAKE_PREFIX_PATH})
        string(REPLACE ":" ";" env_prefix "$ENV{CMAKE_PREFIX_PATH}")
        list(APPEND prefix_path ${env_prefix})
    endif()
    list(REMOVE_DUPLICATES prefix_path)
    set(cache "${CMAKE_CURRENT_BINARY_DIR}/pyside_subbuild_cache.cmake")
    set(_pyside_cache_content "# Written by pyside_binding_subbuild_cache() (PySideBinding.cmake)\n")
    _pyside_cache_entry(CMAKE_BUILD_TYPE STRING "${CMAKE_BUILD_TYPE}")
    _pyside_cache_entry(CMAKE_C_COMPILER FILEPATH "${CMAKE_C_COMPILER}")
    _pyside_cache_entry(CMAKE_CXX_COMPILER FILEPATH "${CMAKE_CXX_COMPILER}")
    _pyside_cache_entry(CMAKE_PREFIX_PATH STRING "${prefix_path}")
    _pyside_cache_entry(Qt6_DIR PATH "${Qt6_DIR}")
    _pyside_cache_entry(CMAKE_INSTALL_LIBDIR STRING "lib")
    _pyside_cache_entry(CMAKE_INSTALL_RPATH STRING "${rpath}")
    _pyside_cache_entry(CMAKE_POSITION_INDEPENDENT_CODE BOOL ON)
    _pyside_cache_entry(OpenGL_GL_PREFERENCE STRING "${OpenGL_GL_PREFERENCE}")
    foreach(kind EXE SHARED MODULE)
        _pyside_cache_entry(CMAKE_${kind}_LINKER_FLAGS STRING "${CMAKE_${kind}_LINKER_FLAGS}")
    endforeach()
    foreach(var CMAKE_OSX_DEPLOYMENT_TARGET CMAKE_OSX_ARCHITECTURES CMAKE_C_COMPILER_LAUNCHER
            CMAKE_CXX_COMPILER_LAUNCHER)
        _pyside_cache_entry(${var} STRING "${${var}}")
    endforeach()
    _pyside_cache_entry(CMAKE_OSX_SYSROOT PATH "${CMAKE_OSX_SYSROOT}")
    file(WRITE "${cache}.tmp" "${_pyside_cache_content}")
    file(COPY_FILE "${cache}.tmp" "${cache}" ONLY_IF_DIFFERENT)
    set(${out} "${cache}" PARENT_SCOPE)
endfunction()
