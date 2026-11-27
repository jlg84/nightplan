# Horizon files

Put each site's horizon files in a folder named after the site's `key` in `config.toml`,
for example `horizons/home/garden.hrz`. Every `.hrz` file in that folder is used.

Format: plain text, one `azimuth altitude` pair per line, in degrees, with azimuth measured
from true north through east. Lines (or line endings) after `#` are ignored. This matches
what N.I.N.A. and Astro Night Companion write.

    # az alt
    0 22.3
    45 15.9
    90 32.9

Points are joined with straight lines, wrapping round from 359° to 0°. If a folder holds
several files, they are merged and the highest altitude at each azimuth wins, so you can
combine surveys from different positions on the same property.

These folders are ignored by git by default, because horizon files can reveal where you live.
