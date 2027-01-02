RecallOS for Windows 10 and 11 (64-bit)

RecallOS records your screen and makes it searchable. Everything stays on your computer.

1. INSTALL WHAT IT USES
   Open Terminal or PowerShell and run:

     winget install UB-Mannheim.TesseractOCR Ollama.Ollama

   Open a new window, then get the models (about 4 GB):

     ollama pull nomic-embed-text
     ollama pull llama3.2:3b
     ollama pull qwen3-vl:2b-instruct

   Without Ollama you can still search by keyword.

2. UNZIP
   Unzip the whole folder to a place where it can stay, for example C:\RecallOS.
   recallos.exe does not work without the _internal folder beside it.

3. START
   Double-click recallos.exe. It checks what is missing and asks before it records anything.

   Windows may say that it protected your PC, because this program is not signed.
   To run it anyway: More info > Run anyway.

4. USE
   Right-click in the folder > Open in Terminal, then for example:

     .\recallos search invoice last week
     .\recallos ask "What was that GitHub repo I looked at on Tuesday?"
     .\recallos open 42
     .\recallos pause 30m
     .\recallos forget --last 15m
     .\recallos cleanup
     .\recallos stop
     .\recallos --help

FREE DISK SPACE
   .\recallos cleanup shows what takes the space and asks which old pictures to delete. Their text
   stays searchable. The oldest captures are deleted by themselves after 90 days, or beyond 20 GB.

UPDATE
   Run .\recallos stop and close the terminal, as Windows does not replace a folder that is open in
   one. Then replace the folder with the new one. Your data is kept.

REMOVE
   Run .\recallos autostart off and .\recallos stop, then delete the folder.
   Your recordings and settings are in %USERPROFILE%\.recallos. Delete that folder too if you do
   not want to keep them. They are not encrypted.

Source and privacy details: https://github.com/KngGoldeneye/RecallOS
License: MIT, see LICENSE.txt
