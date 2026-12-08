# Generate an original English practice clip using a Windows system voice.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech

$desktop = Join-Path (Split-Path $PSScriptRoot -Parent) 'desktop'
$destination = Join-Path $desktop 'english-demo.wav'
$temporary = Join-Path $desktop ('demo-' + [Guid]::NewGuid().ToString('N') + '.wav')
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $english = $voice.GetInstalledVoices() | Where-Object {
        $_.Enabled -and $_.VoiceInfo.Culture.TwoLetterISOLanguageName -eq 'en'
    } | Select-Object -First 1
    if (!$english) { throw 'Add an English speech voice in Windows Settings, then retry.' }
    $voice.SelectVoice($english.VoiceInfo.Name)
    $format = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(
        16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
        [System.Speech.AudioFormat.AudioChannel]::Mono
    )
    $voice.SetOutputToWaveFile($temporary, $format)
    $voice.Speak('Welcome to the classroom caption demo. Today we will compare an offer and an invitation to treat. Consider who made the proposal, what terms they offered, and what their words communicated. Now pause and identify the facts that could change your analysis.')
    $voice.SetOutputToNull()
    Move-Item -LiteralPath $temporary -Destination $destination -Force
    Write-Output "Created $destination"
}
finally {
    $voice.Dispose()
    if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary }
}
