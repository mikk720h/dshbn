# DiscRip – improvement ideas

Every idea here is different from the others (no rewordings). Numbers 1–100 are the list from
before; 101 onwards are new. Sizes: **S** = under an hour, **M** = a few hours, **L** = a day or more.

---

## 1. Ripping and discs

1. Retry a scratched disc more slowly before giving up on a title. **M**
2. Rip from two drives at once in Watch mode. **L**
3. Box-set progress: "disc 3 of 6" and what is still missing. **M**
4. Detect 4K UHD discs as their own disc type. **S**
5. Remember which drive is fastest and prefer it. **S**
6. Warn when a disc gives many read errors and suggest cleaning it. **S**
7. Auto-skip discs already fully ripped (same ContentHash) in Watch mode. **S**
8. Rip a 3D Blu-ray's 2D version by default, 3D as an option. **M**
9. Detect "play all" titles on DVDs too and skip them. **M**
10. Choose the episode order on discs with a strange playlist order. **M**
11. A short rip report per disc: titles, size, time, errors. **S**
12. Pause and resume a running rip by hand. **M**
13. Keep read-error statistics per disc in the history. **S**
14. Spin the drive down after the last disc in Watch mode. **S**
15. Eject only when the next disc is wanted (no ejecting into a closed cabinet). **S**
101. Explain region codes when a DVD/Blu-ray refuses to play because of its region. **S**
102. Discs with several camera angles: pick the angle. **M**
103. Seamless-branching films: rip each cut (theatrical/extended) by its playlist. **M**
104. Spot "fake playlist" protection (dozens of near-identical titles) and pick the real one. **M**
105. Show the disc's title and cover from TheDiscDB in the window while ripping. **S**
106. Rip only chosen chapters (e.g. skip a long intro or credits). **M**
107. Keep TheDiscDB's chapter names in the file. **S**
108. Name chapters of split episodes ("Opening", "Part A", "Part B", "Ending", "Preview"). **M**
109. Make chapters every 5 minutes when a disc has none. **S**
110. Audio-CD mode: rip music CDs to FLAC with track names. **L**
111. Batch-rip a folder of ISO files overnight. **M**
112. Rip BDMV/VIDEO_TS folders from a network share. **S**
113. ~~Notice a disc being inserted instantly (Windows device events) instead of polling.~~ Done (v0.8.5). **M**
114. Drive health over time: failed reads per drive, warn when a drive gets worse. **M**
115. Show whether LibreDrive is active (needed for UHD). **S**
116. Archive mode: a full decrypted disc backup, untouched. **M**
117. Compare the rip's size with TheDiscDB's to catch bad reads. **S**
118. Store a checksum of every raw rip and finished file for later integrity checks. **S**
119. Choose which disc in a stack to rip next (priority list). **S**
120. Better names from disc labels (expand common abbreviations like "S1D2", "BD"). **S**
121. Ask the disc type (movie/series) once per box set, not per disc. **S**
122. Type a disc's barcode to find the exact release. **M**
123. Scan the barcode with the phone camera on the DiscRip web page. **L**
124. Read the disc's own menu metadata (BDMV META) for titles and thumbnails. **M**
125. Detect discs that MakeMKV needs an update for and say so clearly. **S**
126. Rip DVD-Audio / Blu-ray music discs (concerts) with chapter-per-song. **L**
127. Recognise bonus discs in a box set and handle them as extras only. **S**
128. Skip duplicate titles that differ only in language of the opening credits, or keep both. **M**
129. Pick the playlist with the right-language opening/credits automatically. **M**
130. Warn when a disc is a different region version than TheDiscDB's entry. **S**

## 2. Encoding

16. Night mode: encode only between chosen hours. **M**
17. Lower HandBrake's priority while you use the PC. **S**
18. Two encodes at once on GPUs that allow it. **M**
19. Size estimate before the encode starts. **M**
20. Re-encode button for finished files (e.g. stereo → 5.1). **M**
21. Preset per show (one anime preset, one live-action preset). **M**
22. Automatic 4K preset for UHD sources. **S**
23. Lighter preset for low-resolution DVDs. **S**
24. Detect black bars and crop them (and show the crop). **M**
25. Grain-friendly settings for old films. **S**
26. Encode a 1-minute test first to compare quality and size. **M**
27. Stop encoding when the PC runs on battery. **S**
28. Encoding speed history per preset. **S**
29. Choose the encoder (AMD VCE / CPU) per job. **S**
30. Reorder the queue by drag and drop. **M**
131. HDR → SDR version for phones and old TVs (tone mapping), next to the HDR file. **M**
132. Check that HDR10 information survived the encode. **S**
133. Keep Dolby Vision (profile 8) on UHD discs where possible. **L**
134. Detect interlaced DVDs and switch on deinterlacing only for them. **M**
135. Detect telecined NTSC DVDs and restore 23.976 fps. **M**
136. Fix PAL speed-up on old PAL DVDs (25 → 23.976 fps with corrected audio pitch). **L**
137. Optional AI upscaling of DVDs. **L**
138. Denoise option for grainy anime. **S**
139. Quality table per source resolution (DVD / Blu-ray / UHD). **S**
140. Target size per file ("each episode about 1 GB"). **M**
141. Remux-only mode: keep the original video and audio, just pick tracks (no re-encode). **M**
142. AV1 encoding for newer graphics cards. **S**
143. Compare two encoders on a 1-minute clip with screenshots side by side. **M**
144. Before/after screenshots of every encode for a quick quality check. **M**
145. Measure quality with VMAF against the source. **M**
146. Send encode jobs to another PC on the network. **L**
147. Encode chapter-chunks in parallel and join them (faster on strong PCs). **L**
148. Pause encoding when the graphics card gets too hot. **M**
149. Switch Windows to "high performance" while encoding, back afterwards. **S**
150. Encode when Danish electricity is cheapest (Energi Data Service spot prices). **M**
151. Show the electricity cost of each encode. **M**
152. Quiet hours: slower, cooler encoding at night if the PC is in the bedroom. **S**
153. Keep the original's frame rate exactly (VFR → CFR checks). **S**
154. Skip encoding for files already small enough (copy instead). **S**
155. Encode extras with a smaller, faster preset than the main feature. **S**
156. Warn when a preset would make the file bigger than the source. **S**
157. Recover a crashed encode by keeping HandBrake's partial file for inspection. **S**

## 3. Subtitles

31. Turn picture subtitles into text with OCR (SRT). **L**
32. Remember the subtitle choice per box set across seasons. **S**
33. Name subtitle tracks after their content: "English (dialogue)", "Signs & songs". **M**
34. Mark the dialogue subtitle as "default" in the file. **S**
35. Keep signs & songs as a forced track for subbed watching. **S**
36. Search inside subtitles ("which track says 'Asuka'?"). **L**
37. Line-count timeline per track in the check window. **M**
38. Japanese-first mode: Japanese audio + the translation subtitle. **M**
39. Add an external SRT file to a finished file. **S**
40. Shift subtitle timing that is a few seconds off. **M**
41. Spot closed-caption tracks by "(sound)" and "NAME:" patterns (after OCR). **M**
42. Warn when the picked subtitle is empty in the finished file. **S**
43. Zoom the previews in the check window. **S**
44. Compare two tracks line by line. **M**
45. Export a subtitle track as its own file. **S**
158. Move subtitles off the black bars (into the picture) for cinema-scope films. **M**
159. Burn-in option per show, for players that can't show PGS. **S**
160. Shrink PGS subtitles (re-compress) to save space. **M**
161. Even out text-subtitle size and colour across a series. **M**
162. Machine-translate English subtitles to Danish after OCR. **L**
163. Fetch Danish subtitles from OpenSubtitles when the disc has none. **M**
164. Sync downloaded subtitles to the audio automatically. **L**
165. Make a dialogue-only track from closed captions (remove "[music]", "NAME:"). **M**
166. Mark song lyrics lines so they can be hidden. **M**
167. Detect and drop subtitle tracks that are only a disclaimer or logo. **S**
168. Show how much of the film each subtitle track covers (a coverage bar). **S**
169. Remember subtitle choices per release on TheDiscDB-identified discs for everyone (share). **L**
170. Pick subtitles by speaking speed: the track that matches the dub's timing best. **L**

## 4. Audio

46. Name audio tracks "dub" or "original" from disc data. **S**
47. Keep the original lossless track next to the 5.1 AAC (optional). **S**
48. Normalise dialogue volume (night audio). **M**
49. Mark the English audio as default. **S**
50. Detect commentary tracks from the sound itself. **L**
51. Atmos / DTS:X passthrough for home cinema. **S**
52. Extra stereo track for phones and laptops. **S**
53. Order audio tracks: preferred language first. **S**
54. Warn before ripping when no wanted-language audio exists. **S**
55. Remove silent or broken audio tracks. **M**
171. Detect the language of untagged ("und") audio by listening (speech recognition). **L**
172. Detect audio-description tracks by how much talking there is. **L**
173. Loudness report per file (LUFS) so episodes are equally loud. **M**
174. A "dialogue boost" track for watching at low volume. **M**
175. Check audio/video sync after the encode (spot delays). **L**
176. Keep the disc's original track names as a comment next to the new names. **S**
177. Convert 7.1 to 5.1 for sound systems that only have 5.1. **S**
178. Warn when a 5.1 source only has sound in the front speakers (fake 5.1). **M**
179. Per-show audio choice: original language for anime, dub for kids' shows. **M**
180. Keep music-only (isolated score) tracks as extras. **S**

## 5. Episodes and naming

56. Missing-episode report per season. **M**
57. Specials (S00) detection and naming. **M**
58. Absolute numbering for anime (episode 27 instead of S02E01). **M**
59. Multi-episode files named "S01E01-E02". **S**
60. Rename existing files to the naming pattern. **M**
61. Episode titles in your own language from TMDB. **S**
62. Detect "previously on…" recaps as extras. **L**
63. Recognise OVA/film discs inside a series box set. **M**
64. Ask TheDiscDB again for discs it didn't know last time. **S**
65. Send unknown disc info to TheDiscDB (with your OK). **L**
66. Season folders with year: "Season 01 (1995)". **S**
67. Show the planned file names before the rip starts. **S**
68. Undo a wrong numbering (rename everything back). **M**
181. Detect the same episode on two discs (overlap) and rip it once. **M**
182. Use TVDB as a second source for episode order (aired vs DVD order). **M**
183. Choose aired order or DVD order per show. **M**
184. Handle "two-part" episodes that are one file on disc. **M**
185. Name films in a collection with the collection ("Alien 1979 (Alien Collection)") optionally. **S**
186. Original-language titles next to English ones ("Shin Seiki Evangelion"). **S**
187. Year from TMDB when TheDiscDB has none. **S**
188. Edition names for films ("Director's Cut") in Jellyfin's {edition-…} format. **S**
189. Detect a new season starting mid-box-set and switch the session. **M**
190. Ask before renumbering a whole session after an inserted disc. **S**

## 6. Library and Jellyfin

69. Ask Jellyfin to scan after each finished file. **S**
70. Posters, plot and `.nfo` files from TMDB. **M**
71. Extras into Jellyfin's folders (Featurettes, Behind The Scenes). **S**
72. Duplicate check before ripping. **M**
73. Move finished files to the NAS when it's online. **M**
74. Free-space check on the output drive. **S**
75. Keep raw rips out of the library (warning or own subfolder). **S**
76. Clean-up helper for leftovers (.incomplete, raw rips, empty folders). **M**
77. Library statistics: discs, hours, terabytes. **M**
78. Re-compress watched files smaller (from Jellyfin's watch status). **L**
79. Export the library as a spreadsheet. **S**
80. Find library files with wrong audio/subtitle languages. **M**
191. Box-set collections in Jellyfin automatically. **S**
192. Trailers from the disc into Jellyfin's trailer folder. **S**
193. Intro/credits markers for Jellyfin's "skip intro" from chapter names. **M**
194. Support Plex and Emby as well as Jellyfin. **M**
195. Kodi-style `.nfo` files. **S**
196. Tell Sonarr/Radarr when a file is added. **M**
197. Read Jellyseerr requests into a "discs to rip" list. **M**
198. Catalogue of the discs you own (shelf place, case number). **M**
199. Lending log: which disc is lent to whom. **S**
200. Wish list of discs needed to finish a box set. **S**
201. Mark a library item as "ripped from my own disc" in its `.nfo`. **S**
202. Thumbnails for every episode (from a picture at 30%). **S**
203. Detect library files that would play better re-encoded (e.g. MP4 with PGS). **M**
204. Verify the whole library against stored checksums (bit rot). **M**
205. Copy the library to a second drive as a backup, only new files. **M**

## 7. Window and comfort

81. Dark mode. **S**
82. Bigger progress view (cover, total time left). **M**
83. Web page for the phone on the home network. **L**
84. Phone notification (ntfy/Pushover) when a disc or the queue is done. **S**
85. Tray-only mode. **S**
86. Start with Windows (optional). **S**
87. Keyboard shortcuts (R = rip, W = watch). **S**
88. Undo for "Remove from list" and "Clear finished". **M**
89. Settings search box. **M**
90. Danish translation of the window. **M**
91. First-run wizard: folders, presets, languages in 4 steps. **M**
92. Small examples next to each setting. **S**
206. Drag an ISO or MKV onto the window to rip or encode it. **S**
207. Mini window that shows only the progress. **S**
208. Timeline per disc: scan, rip, cut, encode, done. **M**
209. Notifications with the poster. **S**
210. Choose your own "done" sound. **S**
211. Spoken announcement: "Disc two is done". **S**
212. Follow Windows' light/dark setting. **S**
213. Colour-blind friendly status colours. **S**
214. Screen-reader labels on every control. **S**
215. Big-button touch mode for a tablet next to the drive. **M**
216. Total queue time left and the clock time it will finish. **S**
217. Graph of encoding speed over time. **M**
218. Show CPU and GPU load while encoding. **M**
219. Right-click a finished file: open folder / play in VLC. **S**
220. Double-click a finished file to play it. **S**
221. Search box in the queue. **S**
222. Filter the queue by status. **S**
223. Group the queue by disc. **M**
224. History tab of every disc ripped. **M**
225. Notes per disc ("scratched at 0:43"). **S**
226. Window remembers its size, position and last tab. **S**
227. Show the disc's TheDiscDB page with one click. **S**
228. "What happens next" line under the buttons (e.g. "Ripping, then 4 encodes, ~2 h"). **S**
229. Confirm before quitting while a rip runs, with an option to finish the rip first. **S**
230. Compact log view with colours for warnings and errors. **S**

## 8. Automation and connections

231. Machine-readable output (JSON) for scripts. **S**
232. A small local web API to control DiscRip. **M**
233. Home Assistant sensor: idle / ripping / encoding. **M**
234. MQTT status messages. **M**
235. Webhook call when a disc or file is done. **S**
236. Discord or Telegram bot notifications. **S**
237. E-mail report each morning. **M**
238. Weekly clean-up task. **S**
239. Run your own script after each finished file. **S**
240. Run your own script before each rip. **S**
241. Plugin system for your own steps. **L**
242. Start ripping when a smart button is pressed (Home Assistant). **M**
243. Turn a smart plug off after shutdown (speakers, NAS) via Home Assistant. **S**
244. Wake the NAS (Wake-on-LAN) before moving files. **S**
245. Pause encoding when a game starts (detect full-screen apps). **M**

## 9. Reliability and upkeep

93. Settings and session backup to one zip. **S**
94. Check for MakeMKV / HandBrake / MKVToolNix updates. **M**
95. MakeMKV beta-key reminder before it expires. **S**
96. Crash report file to send with one click. **M**
97. Self-test button: fake rip and encode. **M**
98. Lock against two DiscRip windows at once. **S**
99. Log viewer with filters. **M**
100. Auto-update the exe. **L**
246. Handle "disk full" in the middle of a rip cleanly. **M**
247. Retry moves when the NAS was briefly offline. **M**
248. Japanese and other non-Latin titles in file names, tested. **S**
249. Safe file names for both Windows and NAS (SMB) rules. **S**
250. Rotate the log file so it never grows huge. **S**
251. Migrate the config automatically when DiscRip adds settings. **S**
252. Show config mistakes in the Settings window with a fix suggestion. **M**
253. Faster subtitle-picture decoding (move pixel work into Qt). **M**
254. Run the test suite automatically on every change (GitHub Actions). **M**
255. Signed exe so Windows SmartScreen doesn't warn. **M**
256. Installer with Start-menu entries and uninstall. **M**
257. Portable mode: everything (config, queue) next to the exe. **S**
258. Linux AppImage. **M**
259. macOS build. **L**
260. Recover the queue file from its backup if it gets damaged. **S**
261. Warn when the PC is about to sleep during a rip, and keep it awake. **S**
262. Keep working when TheDiscDB or TMDB is down, and try again later. **S**
263. Timeouts for every external program, so nothing hangs forever. **S**
264. A "safe mode" start that ignores the queue and the series session. **S**

## 10. Sharing and data

265. Share track layouts (which subtitle is the dub) between DiscRip users. **L**
266. Import settings from the MakeMKV window. **S**
267. Import HandBrake's own queue. **M**
268. Export a disc's whole plan (titles, tracks, names) to share with a friend. **S**
269. Contribute missing episode numbers back to TheDiscDB (with your OK). **L**
270. Publish anonymous rip statistics per release (speed, errors) for others. **L**

## 11. Smaller touches

271. Show the disc label and drive letter in the window title. **S**
272. Remember the last mode (movie/series) per drive. **S**
273. "Open raw rip folder" button. **S**
274. "Open output folder" button. **S**
275. Copy a file's path with one click. **S**
276. Show each file's size and length in the queue. **S**
277. Tooltips on every queue column. **S**
278. A "what's new" note after updating DiscRip. **S**
279. Show which preset and container each job will use, in the queue. **S**
280. Show which audio/subtitle tracks each job keeps, in the queue. **S**
281. Hide finished jobs older than a week automatically. **S**
282. Sort the queue by name, status or time added. **S**
283. Warn when the rip folder and output folder are the same. **S**
284. Warn when the output folder is on a slow USB stick. **S**
285. Show free space next to each folder in Settings. **S**
286. Test-button for the TMDB token in Settings. **S**
287. Test-button for VLC in Settings. **S**
288. Test-button for Jellyfin in Settings. **S**
289. Explain each error in plain words with a "what to do" line. **M**
290. Link to the log line from each error message. **S**
