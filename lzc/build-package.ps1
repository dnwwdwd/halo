$ErrorActionPreference = "Stop"

$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$dist = Join-Path $root "lzc-dist"
$runtimeDir = Join-Path $dist "runtime\jre"
$lzcDir = Join-Path $dist "lzc"
$jarDest = Join-Path $dist "halo.jar"

$jreUrlDefault = "https://download.bell-sw.com/java/21.0.6+10/bellsoft-jre21.0.6+10-linux-amd64.tar.gz"
$jreUrl = if ($env:LZC_JRE_URL) { $env:LZC_JRE_URL } else { $jreUrlDefault }
$useMirror = if ($env:LZC_USE_MAVEN_MIRROR) { $env:LZC_USE_MAVEN_MIRROR } else { "1" }
if ($env:LZC_JAVA_HOME) {
  $env:JAVA_HOME = $env:LZC_JAVA_HOME
  $env:Path = (Join-Path $env:JAVA_HOME "bin") + ";" + $env:Path
}

Write-Host "[1/5] recreate $dist"
if (Test-Path $dist) {
  Remove-Item -Recurse -Force $dist
}
New-Item -ItemType Directory -Path $runtimeDir -Force | Out-Null
New-Item -ItemType Directory -Path $lzcDir -Force | Out-Null

Push-Location $root
try {
  Write-Host "[2/6] build ui dist"
  if (-not (Get-Command corepack -ErrorAction SilentlyContinue)) {
    throw "corepack not found. Install Node.js with corepack support first."
  }
  corepack enable | Out-Null
  corepack prepare pnpm@10.12.4 --activate | Out-Null
  if (-not (Get-Command pnpm -ErrorAction SilentlyContinue)) {
    throw "pnpm not found after corepack activation."
  }
  Push-Location (Join-Path $root "ui")
  try {
    pnpm install --frozen-lockfile
    pnpm build:packages
    pnpm build
  }
  finally {
    Pop-Location
  }

  Write-Host "[3/6] build bootJar"
  if ($useMirror -eq "1") {
    $initScript = [System.IO.Path]::GetTempFileName()
    @"
allprojects {
    repositories {
        all { repo ->
            if (repo instanceof MavenArtifactRepository) {
                def u = repo.url.toString()
                if (u.contains('repo.maven.apache.org/maven2') || u.contains('repo1.maven.org/maven2')) {
                    repo.url = uri('https://maven.aliyun.com/repository/public')
                }
            }
        }
    }
}
"@ | Set-Content -Path $initScript -NoNewline
    & .\gradlew.bat -I $initScript :application:bootJar
    Remove-Item -Force $initScript
  } else {
    & .\gradlew.bat :application:bootJar
  }

  $jar = Get-ChildItem -Path (Join-Path $root "application\build\libs") -Filter "*.jar" |
    Where-Object { $_.Name -notlike "*-plain.jar" } |
    Select-Object -First 1

  if (-not $jar) {
    throw "bootJar not found under application/build/libs"
  }

  Write-Host "[4/6] copy runtime jar and launcher"
  Copy-Item -Path $jar.FullName -Destination $jarDest -Force
  Copy-Item -Path (Join-Path $root "lzc\run.sh") -Destination (Join-Path $lzcDir "run.sh") -Force

  Write-Host "[5/6] download and extract jre"
  $tmpTgz = Join-Path $env:TEMP ("halo-jre-" + [System.Guid]::NewGuid().ToString() + ".tar.gz")
  Invoke-WebRequest -Uri $jreUrl -OutFile $tmpTgz
  tar -xzf $tmpTgz -C $runtimeDir --strip-components=1
  Remove-Item -Force $tmpTgz

  $javaBin = Join-Path $runtimeDir "bin\java"
  $javaExe = Join-Path $runtimeDir "bin\java.exe"
  if (-not (Test-Path $javaBin) -and -not (Test-Path $javaExe)) {
    throw "embedded java not found after extraction"
  }

  Write-Host "[6/6] copy docs"
  if (Test-Path (Join-Path $root "LICENSE")) {
    Copy-Item -Path (Join-Path $root "LICENSE") -Destination $dist -Force
  }
  if (Test-Path (Join-Path $root "README.md")) {
    Copy-Item -Path (Join-Path $root "README.md") -Destination $dist -Force
  }

  Write-Host "package staging ready: $dist"
}
finally {
  Pop-Location
}
