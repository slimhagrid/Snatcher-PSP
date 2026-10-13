cmake_minimum_required(VERSION 3.11)

project(snatcher)

# Always optimise: psp-cmake leaves CMAKE_BUILD_TYPE empty, which means -O0. -O2 for every build type.
foreach(cfg "" _DEBUG _RELEASE _RELWITHDEBINFO _MINSIZEREL)
    set(CMAKE_C_FLAGS${cfg} "${CMAKE_C_FLAGS${cfg}} -O2")
    set(CMAKE_CXX_FLAGS${cfg} "${CMAKE_CXX_FLAGS${cfg}} -O2")
endforeach()

add_executable(${PROJECT_NAME}
    src/main.c
    src/snlz.c
    src/vdp.c
    src/sgp.c
    src/anim.c
    src/gfx.c
    src/text.c
    src/spvm.c
    src/save.c
    src/gun.c
    src/fx.c
    src/game.c src/audio.c src/rf5c.c src/psg.c src/ym2612.c src/snd.c
)

target_compile_options(${PROJECT_NAME} PRIVATE -O2 -G0 -Wall -fno-strict-aliasing)

target_link_libraries(${PROJECT_NAME} PRIVATE
    pspgum
    pspgu
    pspge
    pspdebug
    pspdisplay
    pspctrl
    psppower
    pspaudio
    m
)

# Optional XMB art lives in pbp/ (ICON0.png, PIC0.png, PIC1.png, SND0.AT3); missing files are skipped.
function(pbp_file out_var filename)
    if(EXISTS ${CMAKE_SOURCE_DIR}/pbp/${filename})
        set(${out_var} ${CMAKE_SOURCE_DIR}/pbp/${filename} PARENT_SCOPE)
    else()
        set(${out_var} NULL PARENT_SCOPE)
    endif()
endfunction()

pbp_file(PBP_ICON ICON0.png)
pbp_file(PBP_PREVIEW PIC0.png)
pbp_file(PBP_BACKGROUND PIC1.png)
pbp_file(PBP_MUSIC SND0.AT3)

create_pbp_file(
    TARGET ${PROJECT_NAME}
    ICON_PATH ${PBP_ICON}
    BACKGROUND_PATH ${PBP_BACKGROUND}
    PREVIEW_PATH ${PBP_PREVIEW}
    MUSIC_PATH ${PBP_MUSIC}
    TITLE "Snatcher PSP"
    VERSION 01.00
    # MEMSIZE 1 unlocks the extra RAM of the PSP-2000 / 3000 (the game needs it).
    MEMSIZE 1
)
