import os
import sys
import threading
import time
# import pandas

class Logger():

    """

    verbosity levels:
        0: critical messages only (v=0: errors, data warnings)
        1: major events (default)
        2: major events + details

    A message's ``v`` is the minimum verbosity at which it prints;
    ``v=0`` messages always print — they flag conditions the user
    must see (task errors, NaN weights), even in silenced runs.

    """

    def __init__(self, verbosity:int=1) -> None:
        self.start_time = time.perf_counter_ns()
        self.total_time = 0
        self.log_list = []
        self.verbosity = verbosity
        self._lock = threading.Lock()
        self._file = None
        self._file_path = None

        self.log('initialize', f"SIMULATION STARTED", v=2)
        self.log('initialize', f"{sys.version}", v=2)
        #self.log('initialize', f"Dependencies: Geopandas:{gpd.__version__}, Numpy:{numpy.__version__}, NetworkX:{numba.__version__}", v=2)

    def start_file(self, path: str) -> None:
        """Open `path` for write, replacing any previous file. Parent dirs are created."""
        path = os.path.normpath(path)
        parent = os.path.dirname(path)
        with self._lock:
            self._close_file_unlocked()
            if parent:
                os.makedirs(parent, exist_ok=True)
            self._file = open(path, "w", encoding="utf-8")
            self._file_path = path

    def close_file(self) -> None:
        with self._lock:
            self._close_file_unlocked()

    def _close_file_unlocked(self) -> None:
        if self._file is not None:
            try:
                self._file.close()
            finally:
                self._file = None
                self._file_path = None

    def log(self, event: str, details:str="", v:int=0):
        log_time = time.perf_counter_ns()

        # if (len(self.log_list) == 0) and (self.verbosity > 0):
        #     print(f"{'total time':^10s} | {'seconds elapsed':^15s} | event")

        with self._lock:
            time_elapsed = log_time - self.start_time
            self.total_time += time_elapsed

            log_entry = {
                "seconds_elapsed": time_elapsed/1e9,
                "cumulative_seconds": self.total_time/1e9,
                'event': event, 
                'details': details,
            }

            # TODO: consider preallocation to avoid memory impact of append
            self.log_list.append(log_entry)


            #self.log_df = pd.concat([self.log_df, pd.DataFrame(log_entry)] ,ignore_index=True)
            if v == 0 or (self.verbosity > 0 and self.verbosity >= v):
                line = (
                    f"{self.total_time/1e9:10.4f} | "
                    f"{time_elapsed/1e9:15.6f} | "
                    f"{event} | "
                    f"{details}"
                )
                print(line)
                if self._file is not None:
                    self._file.write(line + "\n")
                    self._file.flush()
            self.start_time = time.perf_counter_ns()

    def warn(self, warning_text):
        return 

    # @property
    # def log_df(self):
    #     return pandas.DataFrame(self.log_list)
