param(
    [string]$Python = "python",
    [switch]$Exe
)
# Builds the C++ core as a Python extension with zig c++ (no Visual Studio needed),
# optionally followed by a PyInstaller one-file executable.
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$pyinc = & $Python -c "import sysconfig;print(sysconfig.get_paths()['include'])"
$pylib = & $Python -c "import sys,os;print(os.path.join(sys.base_prefix,'libs'))"
$pbinc = & $Python -c "import pybind11;print(pybind11.get_include())"
$ext   = & $Python -c "import sysconfig;print(sysconfig.get_config_var('EXT_SUFFIX'))"
$ver   = & $Python -c "import sys;print(f'{sys.version_info.major}{sys.version_info.minor}')"
$out = Join-Path $root "picodaq\daqcore$ext"

& $Python -m ziglang c++ -std=c++17 -O3 -DNDEBUG -shared -target x86_64-windows-gnu `
    "-I$pyinc" "-I$pbinc" "-I$root\core" "$root\core\bindings.cpp" "-L$pylib" "-lpython$ver" -o $out
if ($LASTEXITCODE) { throw "C++ build failed" }
Write-Host "Built $out"

function Build-Exe($name, $script, $mode, $extra) {
    # PyInstaller logs to stderr; run it via cmd so PowerShell does not treat that as failure.
    $ex = "scipy pandas IPython jupyterlab notebook tkinter PyQt6 PySide6 PySide2 sklearn torch tensorflow fastparquet pyarrow sphinx pytest" + $extra
    $excl = ($ex -split ' ' | ForEach-Object { "--exclude-module $_" }) -join ' '
    $log = Join-Path $env:TEMP "pyi_$name.log"
    cmd /c "`"$Python`" -m PyInstaller --noconfirm --onefile $mode --name $name $excl --paths `"$root`" --collect-binaries picodaq --hidden-import picodaq.daqcore `"$root\$script`" > `"$log`" 2>&1"
    if ($LASTEXITCODE) { Get-Content $log -Tail 20; throw "PyInstaller failed for $name" }
    Write-Host "Executable: $root\dist\$name.exe"
}

if ($Exe) {
    Push-Location $root
    Build-Exe "PicoDAQ" "run_daq.py" "--windowed" ""
    Build-Exe "PicoRate" "run_rate.py" "--console" " PyQt5 pyqtgraph matplotlib cblind"
    Build-Exe "PicoRateGUI" "run_rate_gui.py" "--windowed" ""
    foreach ($n in "PicoDAQ","PicoRate","PicoRateGUI") { Copy-Item "$root\${n}_settings.txt" "$root\dist\" -Force }
    Pop-Location
}
