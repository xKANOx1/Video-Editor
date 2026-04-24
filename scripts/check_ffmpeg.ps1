$ErrorActionPreference = "Stop"

Write-Host "Checking FFmpeg binaries..."

try {
    $ffmpeg = Get-Command ffmpeg -ErrorAction Stop
    $ffprobe = Get-Command ffprobe -ErrorAction Stop

    Write-Host "ffmpeg found at: $($ffmpeg.Source)"
    Write-Host "ffprobe found at: $($ffprobe.Source)"

    ffmpeg -version | Select-Object -First 1
    ffprobe -version | Select-Object -First 1

    Write-Host "FFmpeg check completed successfully."
} catch {
    Write-Error "FFmpeg or FFprobe not found in PATH. Install FFmpeg and restart terminal."
    exit 1
}
