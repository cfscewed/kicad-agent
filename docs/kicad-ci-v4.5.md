# kicad-ci v4.5: neutral names

Needs v4.4. The command that writes the BOM and PNP files in the build image is now `fabfiles`. The files themselves are the same. Build the image
again after copying the files: `docker build -t kicad-ci:latest .`

The parts server uses neutral names too. Its parts search still reads the same website, so that address stays in one line of `part_maker/lcsc.py`.
