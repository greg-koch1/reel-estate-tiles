# Saves the R2 key for aerial.upload as the AWS profile "topotrout-r2", in this Windows user's own folder (%USERPROFILE%\.aws), outside
# any repository. It asks for the three values Cloudflare shows once; the secret isn't shown while you paste it. Nothing is printed
# or sent anywhere. Run it again to replace the key; other profiles in those files stay as they are.
#   iex (Get-Content $HOME\topotrout-aerial\code\aerial\r2-key.ps1 -Raw)
& {
  $id = (Read-Host 'Access Key ID').Trim()
  $typed = Read-Host 'Secret Access Key' -AsSecureString
  $secret = [Net.NetworkCredential]::new('', $typed).Password.Trim()
  $url = (Read-Host 'S3 endpoint (https://...r2.cloudflarestorage.com)').Trim().TrimEnd('/')
  $wrong = @()
  if ($id -notmatch '^[0-9a-f]{32}$') { $wrong += 'the Access Key ID (32 letters and digits)' }
  if ($secret -notmatch '^[0-9a-f]{64}$') { $wrong += 'the Secret Access Key (64 letters and digits)' }
  if ($url -notmatch '^https://[0-9a-f]{32}(\.[a-z]+)?\.r2\.cloudflarestorage\.com$') { $wrong += 'the endpoint (https://<account id>.r2.cloudflarestorage.com)' }
  if ($wrong) { Write-Host "Nothing was saved. Check $($wrong -join ', and ')." -ForegroundColor Yellow; return }
  $dir = Join-Path $env:USERPROFILE '.aws'
  New-Item -ItemType Directory -Force $dir | Out-Null
  $save = {
    param($name, $section, $lines)
    $path = Join-Path $dir $name
    $text = if (Test-Path $path) { [IO.File]::ReadAllText($path) } else { '' }
    $text = [regex]::Replace($text, "(?ms)^\[$([regex]::Escape($section))\].*?(?=^\[|\z)", '').TrimEnd()
    if ($text) { $text += "`r`n`r`n" }
    [IO.File]::WriteAllText($path, $text + "[$section]`r`n" + ($lines -join "`r`n") + "`r`n")
  }
  & $save 'credentials' 'topotrout-r2' @("aws_access_key_id = $id", "aws_secret_access_key = $secret")
  & $save 'config' 'profile topotrout-r2' @('region = auto', "endpoint_url = $url")
  Write-Host 'Saved as profile topotrout-r2. Tell Claude it is done.' -ForegroundColor Green
}
