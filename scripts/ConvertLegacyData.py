#!/usr/bin/env python3

# ==========================================================================================
#
# INFORMATION
#
# ==========================================================================================
#
# One-off tool to convert HISTORIC (legacy) VLF data files into the formats
# currently used by this repository, so the converted files can be copied
# straight into the <data> folder on the Pi.
#
# Legacy input layout (per source, under --input, default examples/data):
#   SunRise/YYYY/YYYY-MM/YYYY-MM-DD.txt   one line: ts,<label>
#   SunSet/YYYY/YYYY-MM/YYYY-MM-DD.txt    one line: ts,<label>
#   Aerial/YYYY/YYYY-MM/YYYY-MM-DD.txt    ts,volts  OR  date,time,volts
#   NOAAxrays/primary/.../*.txt           ts,short,long
#                                         date,time,short,long
#                                         ts,satellite,short,0.05-0.4nm,long,0.1-0.8nm
#   NOAAxrayFlares/primary/.../*.txt      max_ts,max_flux,begin_ts,end_ts,class[,satellite]
#
# Converted output layout (under --output, default examples) matches the
# current data folder layout, so the output can be uploaded as-is:
#   Sun/YYYY/YYYY-MM/YYYY-MM-DD.csv              ts,sunrise,ts,sunset
#   Aerial/<CALLSIGN>/YYYY/YYYY-MM/YYYY-MM-DD.csv ts,volts,callsign
#   NOAA_xray/YYYY/YYYY-MM/YYYY-MM-DD.csv        ts,satellite,short,0.05-0.4nm,long,0.1-0.8nm
#   NOAA_xray_flares/YYYY/YYYY-MM/YYYY-MM-DD.csv begin,satellite,begin_class,
#                                                max,max_class,max_flux,end,end_class
#
# Fields the legacy data does not have (satellite on older records, flare
# begin/end classes) are written blank, as the current collection scripts
# do for values NOAA has not reported.
#
# Flare events are re-filed by the date of their BEGIN time (the current
# convention) and de-duplicated by begin time.
#
# Usage (from the repository root):
#   python scripts/ConvertLegacyData.py sun
#   python scripts/ConvertLegacyData.py aerial --callsign DHO38
#   python scripts/ConvertLegacyData.py xrays flares
#   python scripts/ConvertLegacyData.py all
#
# All timestamps are UTC, format "YYYY-MM-DD hh:mm:ss".
#
# ==========================================================================================
#
# PROGRAM CODE
#
# ==========================================================================================

import argparse
import os
import sys
from datetime import datetime

TIME_FORMAT = '%Y-%m-%d %H:%M:%S'
ENERGY_SHORT = '0.05-0.4nm'
ENERGY_LONG = '0.1-0.8nm'

SOURCES = ('sun', 'aerial', 'xrays', 'flares')


def parse_timestamp(text):
    """'YYYY-MM-DD hh:mm:ss' -> datetime, or None."""
    try:
        return datetime.strptime(text.strip(), TIME_FORMAT)
    except (TypeError, ValueError):
        return None


def day_files(root):
    """Yield (day, path) for every daily file under root, sorted by name."""
    for folder, _dirs, files in sorted(os.walk(root)):
        for name in sorted(files):
            day = os.path.splitext(name)[0]
            try:
                datetime.strptime(day, '%Y-%m-%d')
            except ValueError:
                continue
            yield day, os.path.join(folder, name)


def output_path(output_root, parts, day):
    """<output>/<parts...>/YYYY/YYYY-MM/YYYY-MM-DD.csv (folders created)."""
    path = os.path.join(output_root, *parts, day[:4], day[:7], f'{day}.csv')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


def read_lines(path):
    """Non-blank lines, with stray NUL bytes (power-cut artifacts) removed."""
    with open(path, errors='replace') as data_file:
        return [clean for line in data_file
                if (clean := line.replace('\x00', '').strip())]


# ==========================================================================================
#
# Sun: merge SunRise + SunSet daily files into one Sun daily file
#
# ==========================================================================================

def read_sun_time(path):
    """Last parseable timestamp in a legacy SunRise/SunSet file, or None."""
    when = None
    for line in read_lines(path):
        parsed = parse_timestamp(line.split(',', 1)[0])
        if parsed:
            when = parsed
    return when


def convert_sun(input_root, output_root):
    rises = dict(day_files(os.path.join(input_root, 'SunRise')))
    sets = dict(day_files(os.path.join(input_root, 'SunSet')))
    written = skipped = 0
    for day in sorted(set(rises) | set(sets)):
        sunrise = read_sun_time(rises[day]) if day in rises else None
        sunset = read_sun_time(sets[day]) if day in sets else None
        if sunrise is None or sunset is None:
            missing = 'sunrise' if sunrise is None else 'sunset'
            print(f'  WARNING: {day} skipped - no {missing} time')
            skipped += 1
            continue
        path = output_path(output_root, ['Sun'], day)
        with open(path, 'w') as data_file:
            data_file.write(f'{sunrise:{TIME_FORMAT}},sunrise,'
                            f'{sunset:{TIME_FORMAT}},sunset\n')
        written += 1
    print(f'Sun: {written} daily files written, {skipped} days skipped')


# ==========================================================================================
#
# Aerial: add the callsign, normalise "date,time,volts" records
#
# ==========================================================================================

def convert_aerial(input_root, output_root, callsign):
    written = bad = 0
    for day, path in day_files(os.path.join(input_root, 'Aerial')):
        rows = []
        for line in read_lines(path):
            fields = line.split(',')
            if len(fields) == 3 and ' ' not in fields[0]:
                # date,time,volts -> date time,volts
                fields = [f'{fields[0]} {fields[1]}', fields[2]]
            when = parse_timestamp(fields[0]) if len(fields) == 2 else None
            if when is None:
                print(f'  WARNING: unusable record in {path}: {line}')
                bad += 1
                continue
            try:
                value = f'{float(fields[1]):.3f}'
            except ValueError:
                value = 'nan'
            rows.append(f'{when:{TIME_FORMAT}},{value},{callsign}\n')
        if rows:
            with open(output_path(output_root, ['Aerial', callsign],
                                  day), 'w') as data_file:
                data_file.writelines(rows)
            written += 1
    print(f'Aerial: {written} daily files written ({callsign}), '
          f'{bad} unusable records skipped')


# ==========================================================================================
#
# NOAA X-rays: normalise to ts,satellite,short,0.05-0.4nm,long,0.1-0.8nm
#
# ==========================================================================================

def parse_xray_record(fields):
    """Legacy x-ray record fields -> (when, satellite, short, long), or None."""
    if len(fields) == 4 and ' ' not in fields[0]:
        # date,time,short,long -> ts,short,long
        fields = [f'{fields[0]} {fields[1]}', fields[2], fields[3]]
    if len(fields) == 3:                       # ts,short,long
        when, satellite, short, long_ = fields[0], '', fields[1], fields[2]
    elif len(fields) == 6:                     # already the current format
        when, satellite, short, long_ = (fields[0], fields[1],
                                         fields[2], fields[4])
    else:
        return None
    when = parse_timestamp(when)
    if when is None:
        return None
    try:
        return when, satellite, float(short), float(long_)
    except ValueError:
        return None


def convert_xrays(input_root, output_root):
    written = bad = 0
    for day, path in day_files(os.path.join(input_root, 'NOAAxrays',
                                            'primary')):
        rows = []
        for line in read_lines(path):
            record = parse_xray_record(line.split(','))
            if record is None:
                print(f'  WARNING: unusable record in {path}: {line}')
                bad += 1
                continue
            when, satellite, short, long_ = record
            rows.append(f'{when:{TIME_FORMAT}},{satellite},'
                        f'{short:.4e},{ENERGY_SHORT},'
                        f'{long_:.4e},{ENERGY_LONG}\n')
        if rows:
            with open(output_path(output_root, ['NOAA_xray'],
                                  day), 'w') as data_file:
                data_file.writelines(rows)
            written += 1
    print(f'NOAA x-rays: {written} daily files written, '
          f'{bad} unusable records skipped')


# ==========================================================================================
#
# NOAA X-ray flares: reorder fields, re-file by begin date, de-duplicate
#
# ==========================================================================================

def parse_flare_record(fields):
    """Legacy flare record -> (begin, satellite, max, max_class, max_flux,
    end), or None. Legacy order: max_ts,max_flux,begin_ts,end_ts,class[,sat]"""
    if len(fields) not in (5, 6):
        return None
    max_time = parse_timestamp(fields[0])
    begin = parse_timestamp(fields[2])
    end = parse_timestamp(fields[3])
    if begin is None:
        return None
    try:
        max_flux = f'{float(fields[1]):.4e}'
    except ValueError:
        max_flux = ''
    satellite = fields[5].strip() if len(fields) == 6 else ''
    return begin, satellite, max_time, fields[4].strip(), max_flux, end


def convert_flares(input_root, output_root):
    # events keyed day -> begin ts -> row, so duplicates across the legacy
    # 7-day overlapping files collapse to the most recently read row
    days = {}
    bad = 0
    for _day, path in day_files(os.path.join(input_root, 'NOAAxrayFlares',
                                             'primary')):
        for line in read_lines(path):
            record = parse_flare_record(line.split(','))
            if record is None:
                print(f'  WARNING: unusable record in {path}: {line}')
                bad += 1
                continue
            begin, satellite, max_time, max_class, max_flux, end = record
            row = ','.join([
                f'{begin:{TIME_FORMAT}}',
                satellite,
                '',                                        # begin_class unknown
                f'{max_time:{TIME_FORMAT}}' if max_time else '',
                max_class,
                max_flux,
                f'{end:{TIME_FORMAT}}' if end else '',
                '',                                        # end_class unknown
            ])
            days.setdefault(f'{begin:%Y-%m-%d}',
                            {})[f'{begin:{TIME_FORMAT}}'] = row
    for day, events in sorted(days.items()):
        with open(output_path(output_root, ['NOAA_xray_flares'],
                              day), 'w') as data_file:
            for begin in sorted(events):
                data_file.write(events[begin] + '\n')
    print(f'NOAA x-ray flares: {len(days)} daily files written, '
          f'{bad} unusable records skipped')


# ==========================================================================================
#
# Main program
#
# ==========================================================================================

def parse_arguments():
    repository = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    parser = argparse.ArgumentParser(
        description='Convert legacy VLF data files to the current formats')
    parser.add_argument(
        'sources', nargs='+', choices=SOURCES + ('all',),
        help='legacy data source(s) to convert')
    parser.add_argument(
        '--input', default=os.path.join(repository, 'examples', 'data'),
        help='folder holding the legacy SunRise/SunSet/Aerial/NOAA folders '
             '(default: examples/data)')
    parser.add_argument(
        '--output', default=os.path.join(repository, 'examples'),
        help='folder to write the converted Sun/Aerial/NOAA_xray/'
             'NOAA_xray_flares folders into (default: examples)')
    parser.add_argument(
        '--callsign', default='DHO38',
        help='callsign recorded in converted Aerial data (default: DHO38)')
    return parser.parse_args()


def main():
    arguments = parse_arguments()
    sources = SOURCES if 'all' in arguments.sources else arguments.sources
    if not os.path.isdir(arguments.input):
        print(f'Input folder not found: {arguments.input}', file=sys.stderr)
        return 1
    if 'sun' in sources:
        convert_sun(arguments.input, arguments.output)
    if 'aerial' in sources:
        convert_aerial(arguments.input, arguments.output, arguments.callsign)
    if 'xrays' in sources:
        convert_xrays(arguments.input, arguments.output)
    if 'flares' in sources:
        convert_flares(arguments.input, arguments.output)
    return 0


if __name__ == '__main__':
    sys.exit(main())
