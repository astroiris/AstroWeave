#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>

typedef int (__cdecl *PythonMain)(int, wchar_t **);

static int launch_error(const wchar_t *message)
{
#ifdef ASTROWEAVE_DESKTOP
    MessageBoxW(NULL, message, L"AstroWeave", MB_OK | MB_ICONERROR);
#else
    fwprintf(stderr, L"AstroWeave: %ls\n", message);
#endif
    return 1;
}

static int run(int argc, wchar_t **argv)
{
    wchar_t library_path[32768];
    const wchar_t library[] = L"runtime\\python313.dll";
    DWORD length = GetModuleFileNameW(NULL, library_path, ARRAYSIZE(library_path));
    if (!length || length >= ARRAYSIZE(library_path))
        return launch_error(L"Could not locate the AstroWeave installation.");
    wchar_t *filename = wcsrchr(library_path, L'\\');
    if (!filename)
        return launch_error(L"Could not locate the AstroWeave runtime directory.");
    ++filename;
    if (filename - library_path + ARRAYSIZE(library) > ARRAYSIZE(library_path))
        return launch_error(L"The AstroWeave installation path is too long.");
    /* The embedded interpreter lives one level below both launchers.
       Extension modules loaded later also need its bundled VC runtime. */
    wcscpy(filename, L"runtime");
    if (!AddDllDirectory(library_path))
        return launch_error(L"Could not register the bundled runtime directory.");
    wcscpy(filename, library);

#ifdef ASTROWEAVE_DESKTOP
    /* Python and Qt use the Universal CRT. Explorer may start a GUI
       process with no console, leaving all three streams detached. */
    if (_fileno(stdin) < 0) _wfreopen(L"NUL", L"r", stdin);
    if (_fileno(stdout) < 0) _wfreopen(L"NUL", L"w", stdout);
    if (_fileno(stderr) < 0) _wfreopen(L"NUL", L"w", stderr);
#endif
    HANDLE running = CreateMutexW(NULL, FALSE, L"Local\\AstroWeaveRunning");
    HMODULE python = LoadLibraryExW(library_path, NULL,
                                   LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
    if (!python)
        return launch_error(L"Could not load the bundled Python runtime. Reinstall AstroWeave to restore it.");
    PythonMain python_main = (PythonMain)GetProcAddress(python, "Py_Main");
    if (!python_main)
        return launch_error(L"The bundled Python runtime is incomplete.");

    wchar_t *options[] = {argv[0], L"-X", L"utf8", L"-m", L"astroweave",
#ifndef ASTROWEAVE_DESKTOP
                          L"--terminal",
#endif
    };
    wchar_t **arguments = calloc((size_t)argc + ARRAYSIZE(options), sizeof(*arguments));
    if (!arguments)
        return launch_error(L"Could not allocate memory to start AstroWeave.");
    for (size_t index = 0; index < ARRAYSIZE(options); ++index)
        arguments[index] = options[index];
    for (int index = 1; index < argc; ++index)
        arguments[ARRAYSIZE(options) + index - 1] = argv[index];
    int result = python_main(argc - 1 + ARRAYSIZE(options), arguments);
    free(arguments);
    if (running)
        CloseHandle(running);
#ifdef ASTROWEAVE_DESKTOP
    if (result)
        launch_error(L"AstroWeave could not start. Run astrow.exe -desk for details.");
#endif
    return result;
}

#ifdef ASTROWEAVE_DESKTOP
int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR command, int show)
{
    (void)instance;
    (void)previous;
    (void)command;
    (void)show;
    int argc;
    wchar_t **argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!argv)
        return launch_error(L"Could not read the AstroWeave command line.");
    int result = run(argc, argv);
    LocalFree(argv);
    return result;
}
#else
int wmain(int argc, wchar_t **argv)
{
    return run(argc, argv);
}
#endif
