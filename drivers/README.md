# Bundled Windows browser drivers

The Windows package includes these drivers so school PCs that can reach the
Qingguo site but cannot download drivers from the browser CDNs can still log in.
The connector tries the bundled drivers first and falls back to Selenium
Manager (network) when the installed browser does not match.

| Browser | Version | Driver |
| --- | --- | --- |
| Chrome | 159.0.8154.107 | Chrome for Testing `chromedriver-win64` |
| Chrome | 158.0.8127.107 | Chrome for Testing `chromedriver-win64` |
| Chrome | 156.0.8078.80 | Chrome for Testing `chromedriver-win64` |
| Edge | 159.0.4402.55 | Microsoft Edge WebDriver `edgedriver_win64` |
| Edge | 158.0.4370.61 | Microsoft Edge WebDriver `edgedriver_win64` |
| Edge | 156.0.4314.140 | Microsoft Edge WebDriver `edgedriver_win64` (Extended Stable) |

Sources:

- https://googlechromelabs.github.io/chrome-for-testing/
- https://developer.microsoft.com/en-us/microsoft-edge/tools/webdriver/

Manual overrides: `WORKCOUNT_CHROMEDRIVER` and `WORKCOUNT_EDGEDRIVER` point at a
matching `chromedriver.exe`/`msedgedriver.exe`.
