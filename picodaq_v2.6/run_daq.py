import sys

if len(sys.argv) >= 3 and sys.argv[1] == "export":
    from picodaq.__main__ import export
    export(*sys.argv[2:4])
else:
    from picodaq.gui import main
    main()
